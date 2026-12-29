"""Country benchmark datasets must not contain subnational entities.

Every expected entity in geo_countries_en and geo_countries_multilingual is in
the ``country/`` namespace or stored as ``geo.country``. ``country/`` IDs
(ISO 3166-1 countries and territories) pass even when stored as geo.admin1.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

_DATA_DIR = Path(__file__).parent.parent.parent / "benchmarks" / "data"
_SQLITE_PATH = Path("data/build/shared/geo/entities.sqlite")

_SUBNATIONAL_TYPES = frozenset(
    {
        "geo.admin1",
        "geo.admin2",
        "geo.admin3",
        "geo.admin4",
        "geo.admin5",
        "geo.city",
    }
)


def _load_store_types() -> dict[str, str]:
    if not _SQLITE_PATH.exists():
        return {}
    conn = sqlite3.connect(str(_SQLITE_PATH))
    try:
        rows = conn.execute("SELECT entity_id, entity_type FROM entities").fetchall()
        return dict(rows)
    finally:
        conn.close()


def _check_contamination(
    parquet_path: Path,
    store_types: dict[str, str],
) -> list[str]:
    """Describe each row whose first expected_id is a subnational non-``country/`` entity."""
    try:
        import polars as pl
    except ImportError:
        pytest.skip("polars not available")

    df = pl.read_parquet(parquet_path)
    violations: list[str] = []
    for row in df.iter_rows(named=True):
        eids = row.get("expected_ids") or []
        if not eids:
            continue
        eid = eids[0]
        if eid.startswith("country/"):
            continue
        stype = store_types.get(eid, "")
        if stype in _SUBNATIONAL_TYPES:
            violations.append(
                f"query={row['query']!r} expected_id={eid!r} store_type={stype!r}"
            )
    return violations


@pytest.fixture(scope="module")
def store_types() -> dict[str, str]:
    return _load_store_types()


@pytest.mark.skipif(
    not _DATA_DIR.joinpath("geo_countries_en.parquet").exists(),
    reason="geo_countries_en.parquet not found",
)
def test_geo_countries_en_has_no_subnational_contamination(
    store_types: dict[str, str],
) -> None:
    path = _DATA_DIR / "geo_countries_en.parquet"
    violations = _check_contamination(path, store_types)
    assert violations == [], (
        f"geo_countries_en contains {len(violations)} contaminated row(s):\n"
        + "\n".join(f"  {v}" for v in violations[:20])
        + ("\n  ... (truncated)" if len(violations) > 20 else "")
    )


@pytest.mark.skipif(
    not _DATA_DIR.joinpath("geo_countries_multilingual.parquet").exists(),
    reason="geo_countries_multilingual.parquet not found",
)
def test_geo_countries_multilingual_has_no_subnational_contamination(
    store_types: dict[str, str],
) -> None:
    path = _DATA_DIR / "geo_countries_multilingual.parquet"
    violations = _check_contamination(path, store_types)
    assert violations == [], (
        f"geo_countries_multilingual contains {len(violations)} contaminated row(s):\n"
        + "\n".join(f"  {v}" for v in violations[:20])
        + ("\n  ... (truncated)" if len(violations) > 20 else "")
    )


@pytest.mark.skipif(
    not _DATA_DIR.joinpath("geo_countries_en.parquet").exists(),
    reason="geo_countries_en.parquet not found",
)
def test_geo_countries_en_retains_iso_territories(
    store_types: dict[str, str],
) -> None:
    """ISO 3166-1 territories stored as geo.admin1 stay in the EN dataset.

    These are American Samoa (ASM), Guam (GUM), Guadeloupe (GLP) and Christmas
    Island (CXR).
    """
    try:
        import polars as pl
    except ImportError:
        pytest.skip("polars not available")

    path = _DATA_DIR / "geo_countries_en.parquet"
    df = pl.read_parquet(path)
    all_ids = df["expected_ids"].explode().unique().to_list()

    required = {"country/ASM", "country/GUM", "country/GLP", "country/CXR"}
    missing = required - set(all_ids)
    assert not missing, (
        f"geo_countries_en is missing ISO 3166-1 territories: {sorted(missing)}"
    )


@pytest.mark.skipif(
    not (_DATA_DIR / "geo_countries_en.parquet").exists(),
    reason="geo_countries_en.parquet not found",
)
def test_wikidata_builder_drops_non_country_namespace_ids() -> None:
    """The wikidata builder drops rows whose expected_id is not ``country/``.

    Bindings for Q10864048 (admin1) or Q515 (city) can resolve to geo.admin1
    entities in the store.
    """
    from unittest.mock import MagicMock, patch

    from benchmarks.build.sources.wikidata import build

    store = MagicMock()

    def lookup_code(system: str, value: str) -> list[str]:
        mapping = {
            ("wikidata", "q999"): ["wikidataId/Q999"],  # stands for an admin1
            ("wikidata", "q30"): ["country/USA"],
        }
        return mapping.get((system, value), [])

    store.lookup_code.side_effect = lookup_code

    import json

    bindings = [
        {
            "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q999"},
            "itemLabel": {"type": "literal", "value": "Fake Province"},
        },
        {
            "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q30"},
            "itemLabel": {"type": "literal", "value": "United States of America"},
        },
    ]
    body = json.dumps({"results": {"bindings": bindings}}).encode("utf-8")
    resp = MagicMock()
    resp.read.return_value = body
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            return_value=resp,
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows = build(store=store, languages=["en"])

    entity_ids = {r.expected_ids[0] for r in rows}
    assert "wikidataId/Q999" not in entity_ids, (
        "wikidata builder leaked a non-country/ entity (admin1/city contamination)"
    )
    assert "country/USA" in entity_ids, (
        "wikidata builder dropped a legitimate country/ entity"
    )
