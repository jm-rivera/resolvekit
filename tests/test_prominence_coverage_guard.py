"""The committed geo.countries pack has prominence values.

Prominence enrichment (``scripts/build/enrich_prominence.py``) writes into the
shared geo staging store. A plain ``build_data`` rebuild that skips it produces a
countries pack with no prominence, which removes the popularity prior that the
resolver and ``suggest()`` rely on.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

_COUNTRIES_DB = (
    Path(__file__).resolve().parents[1]
    / "src/resolvekit/_data/geo/countries/entities.sqlite"
)

# 238 of 239 countries have prominence. The rest have no Wikidata sitelink or
# population signal. The floor allows for signal drift and fails a missing enrich.
_MIN_COVERAGE = 0.90


def _country_prominence_coverage() -> tuple[int, int]:
    """Return (with_prominence, total) for the geo.country tier."""
    conn = sqlite3.connect(f"file:{_COUNTRIES_DB}?mode=ro", uri=True)
    try:
        total = conn.execute(
            "SELECT COUNT(*) FROM entities WHERE entity_type = 'geo.country'"
        ).fetchone()[0]
        with_prom = conn.execute(
            """
            SELECT COUNT(*) FROM entities
            WHERE entity_type = 'geo.country'
              AND json_extract(attrs_json, '$.prominence') IS NOT NULL
            """
        ).fetchone()[0]
    finally:
        conn.close()
    return with_prom, total


def test_committed_countries_pack_has_prominence() -> None:
    with_prom, total = _country_prominence_coverage()
    assert total > 0, f"No geo.country entities found in {_COUNTRIES_DB}"
    coverage = with_prom / total
    assert coverage >= _MIN_COVERAGE, (
        f"Committed geo.countries pack has prominence on only {with_prom}/{total} "
        f"entities ({coverage:.1%} < {_MIN_COVERAGE:.0%}). The enrich step was likely "
        "skipped on the last rebuild. Regenerate with the 3-step flow: "
        "build_data -> `uv run python -m scripts.build.enrich_prominence` -> build_data."
    )


def test_committed_countries_prominence_is_normalized() -> None:
    """Prominence is min-max normalized to [0, 1]."""
    conn = sqlite3.connect(f"file:{_COUNTRIES_DB}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT entity_id, attrs_json FROM entities WHERE entity_type = 'geo.country'"
        ).fetchall()
    finally:
        conn.close()
    for entity_id, attrs_json in rows:
        prominence = json.loads(attrs_json).get("prominence")
        if prominence is None:
            continue
        assert 0.0 <= prominence <= 1.0, (
            f"{entity_id} has out-of-range prominence {prominence!r}; expected [0, 1]."
        )
