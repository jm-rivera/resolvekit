"""Offline characterization tests for the calibration adapters.

The mocks replace ``urlopen``, ``time.sleep`` and the GeoNames ``download_geonames``.
"""

from __future__ import annotations

import csv
import io
import json
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from resolvekit._core.model.entity import EntityRecord
from resolvekit.calibration.adapters._wikidata_client import ORG_ENTITY_TYPES
from resolvekit.calibration.adapters.geonames import geonames_generate_geo_pairs
from resolvekit.calibration.adapters.wikidata import (
    wikidata_generate_geo_pairs,
    wikidata_generate_org_pairs,
)
from tests.conftest import MockEntityStore

_WIKIDATA_URLOPEN = (
    "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen"
)
_WIKIDATA_SLEEP = "resolvekit.calibration.adapters.wikidata.time.sleep"


def _make_mock_store(mapping: dict[tuple[str, str], list[str]]) -> MagicMock:
    """Build a mock EntityStore where lookup_code uses ``mapping``."""
    store = MagicMock()

    def lookup_code(system: str, value: str) -> list[str]:
        return mapping.get((system, value), [])

    store.lookup_code.side_effect = lookup_code
    return store


def _sparql_response_cm(bindings: list[dict]) -> MagicMock:
    """Return a context-manager mock whose .read() yields SPARQL JSON bytes."""
    body = json.dumps({"results": {"bindings": bindings}}).encode("utf-8")
    resp = MagicMock()
    resp.read.return_value = body
    cm = MagicMock()
    cm.__enter__ = MagicMock(return_value=resp)
    cm.__exit__ = MagicMock(return_value=False)
    return cm


def _build_geonames_zip(tmp_path: Path, tsv_rows: list[list[str]]) -> Path:
    """Write a zip containing alternateNames.txt from ``tsv_rows``."""
    zip_path = tmp_path / "alternateNames.zip"
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter="\t", lineterminator="\n")
    for row in tsv_rows:
        writer.writerow(row)
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("alternateNames.txt", buf.getvalue())
    return zip_path


def _build_country_info(tmp_path: Path, rows: list[tuple[str, str]]) -> Path:
    """Write a minimal countryInfo.txt mapping iso2 to geonameId."""
    # cols[0]=iso2, cols[16]=geonameId; pad the rest with tabs.
    path = tmp_path / "countryInfo.txt"
    lines = ["# comment\n"]
    for iso2, geoname_id in rows:
        cols = [iso2] + [""] * 15 + [geoname_id]
        lines.append("\t".join(cols) + "\n")
    path.write_text("".join(lines))
    return path


def _make_geonames_store(
    entities: dict[str, str],
    codes: dict[tuple[str, str], list[str]],
) -> MockEntityStore:
    """Build a MockEntityStore for GeoNames full-flow tests."""
    records: dict[str, EntityRecord] = {}
    for eid, cname in entities.items():
        records[eid] = EntityRecord(
            entity_id=eid,
            entity_type="geo.country",
            canonical_name=cname,
            canonical_name_norm=cname.lower(),
            names=[],
        )
    return MockEntityStore(entities=records, codes=codes)


@pytest.mark.integration
def test_wikidata_org_adapter_generate_pairs() -> None:
    """wikidata_generate_org_pairs: name, domain, entity types, and output LabeledExamples."""
    # The values are pinned by the _wikidata_client unit tests.
    assert ORG_ENTITY_TYPES

    bindings = [
        {
            "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q7164"},
            "itemLabel": {"type": "literal", "value": "United Nations"},
        },
    ]
    store = _make_mock_store({("wikidata", "q7164"): ["org/UN"]})

    with (
        patch(_WIKIDATA_SLEEP),
        patch(_WIKIDATA_URLOPEN, return_value=_sparql_response_cm(bindings)),
    ):
        examples = wikidata_generate_org_pairs(store=store, languages=["en"])

    assert len(examples) >= 1
    ex = next(e for e in examples if e.query_text == "United Nations")
    assert ex.expected_entity_id == "org/UN"
    assert ex.source_adapter == "wikidata_org"
    assert ex.domain == "org"


@pytest.mark.integration
def test_wikidata_geo_fetch_caches(tmp_path: Path) -> None:
    """wikidata_generate_geo_pairs: first call writes cache; second hits cache."""
    bindings = [
        {
            "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q30"},
            "itemLabel": {"type": "literal", "value": "United States of America"},
        },
    ]
    store = _make_mock_store({("wikidata", "q30"): ["country/USA"]})

    with (
        patch(_WIKIDATA_SLEEP),
        patch(_WIKIDATA_URLOPEN, return_value=_sparql_response_cm(bindings)),
    ):
        examples_first = wikidata_generate_geo_pairs(
            store=store, languages=["en"], cache_dir=tmp_path
        )

    # One cache file per entity type and language.
    cache_files = list(tmp_path.glob("wikidata_wikidata_geo_*.json"))
    assert len(cache_files) > 0

    # The second call must be served from the cache.
    with (
        patch(_WIKIDATA_SLEEP),
        patch(_WIKIDATA_URLOPEN, side_effect=OSError("network disabled")),
    ):
        examples_second = wikidata_generate_geo_pairs(
            store=store, languages=["en"], cache_dir=tmp_path
        )

    texts_first = {e.query_text for e in examples_first}
    texts_second = {e.query_text for e in examples_second}
    assert "United States of America" in texts_first
    assert texts_first == texts_second


@pytest.mark.integration
def test_wikidata_label_qid_fallback_skipped() -> None:
    """Canonical label starting 'Q' is dropped; altLabel starting 'Q' is kept."""
    bindings = [
        {
            # Wikidata returns the QID as itemLabel when an entity has no label
            "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q999"},
            "itemLabel": {"type": "literal", "value": "Q999"},
            "altLabel": {"type": "literal", "value": "Q999-alias"},
        },
    ]
    store = _make_mock_store({("wikidata", "q999"): ["country/X99"]})

    with (
        patch(_WIKIDATA_SLEEP),
        patch(_WIKIDATA_URLOPEN, return_value=_sparql_response_cm(bindings)),
    ):
        examples = wikidata_generate_geo_pairs(store=store, languages=["en"])

    query_texts = {e.query_text for e in examples}
    assert "Q999" not in query_texts
    # Only the canonical label is filtered
    assert "Q999-alias" in query_texts


@pytest.mark.integration
def test_geonames_adapter_full_flow(tmp_path: Path) -> None:
    """geonames_generate_geo_pairs: full zip path, isolanguage skip, iso2 bridge."""
    # TSV rows: alternateNameId, geonameId, isolanguage, alternateName, ...
    tsv_rows = [
        ["1", "2635167", "en", "United Kingdom", "1", "", "", "", "", ""],
        ["2", "2635167", "en", "Britain", "", "", "", "", "", ""],
        [
            "3",
            "2635167",
            "link",
            "https://en.wikipedia.org/wiki/UK",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        ["4", "2635167", "iata", "LHR", "", "", "", "", "", ""],
    ]
    zip_path = _build_geonames_zip(tmp_path, tsv_rows)
    country_info_path = _build_country_info(tmp_path, [("gb", "2635167")])

    store = _make_geonames_store(
        entities={"country/GBR": "United Kingdom"},
        codes={("iso2", "gb"): ["country/GBR"]},
    )

    def _fake_download(url: str, cache_dir: Path | None) -> Path:
        from resolvekit.calibration.adapters.geonames import (
            COUNTRY_INFO_URL,
            GEONAMES_URL,
        )

        if url == GEONAMES_URL:
            return zip_path
        if url == COUNTRY_INFO_URL:
            return country_info_path
        raise ValueError(f"unexpected url: {url}")

    with patch(
        "resolvekit.calibration.adapters.geonames.download_geonames",
        side_effect=_fake_download,
    ):
        examples = geonames_generate_geo_pairs(store=store, languages=["en"])

    query_texts = {e.query_text for e in examples}
    assert "United Kingdom" in query_texts
    assert "Britain" in query_texts
    # The link and iata rows are excluded
    assert "https://en.wikipedia.org/wiki/UK" not in query_texts
    assert "LHR" not in query_texts

    for ex in examples:
        assert ex.source_adapter == "geonames"
        assert ex.domain == "geo"
        assert ex.expected_entity_id == "country/GBR"


@pytest.mark.integration
def test_geonames_direct_geonames_code_lookup(tmp_path: Path) -> None:
    """geonames_generate_geo_pairs tries the ``geonames`` code before iso2."""
    # geonameId "9999999" maps directly in the store
    tsv_rows = [
        ["1", "9999999", "en", "Testlandia", "1", "", "", "", "", ""],
    ]
    zip_path = _build_geonames_zip(tmp_path, tsv_rows)
    # countryInfo has no entry for 9999999, so an iso2 lookup would fail
    country_info_path = _build_country_info(tmp_path, [("gb", "2635167")])

    store = _make_geonames_store(
        entities={"country/TST": "Testlandia"},
        codes={("geonames", "9999999"): ["country/TST"]},
    )

    def _fake_download(url: str, cache_dir: Path | None) -> Path:
        from resolvekit.calibration.adapters.geonames import (
            COUNTRY_INFO_URL,
            GEONAMES_URL,
        )

        if url == GEONAMES_URL:
            return zip_path
        if url == COUNTRY_INFO_URL:
            return country_info_path
        raise ValueError(f"unexpected url: {url}")

    with patch(
        "resolvekit.calibration.adapters.geonames.download_geonames",
        side_effect=_fake_download,
    ):
        examples = geonames_generate_geo_pairs(store=store, languages=["en"])

    assert len(examples) == 1
    ex = examples[0]
    assert ex.query_text == "Testlandia"
    assert ex.expected_entity_id == "country/TST"
    assert ex.source_adapter == "geonames"
    assert ex.domain == "geo"


def test_wikidata_failed_request_raises_and_is_not_cached(tmp_path: Path) -> None:
    with (
        patch(_WIKIDATA_SLEEP),
        patch(_WIKIDATA_URLOPEN, side_effect=OSError("network down")) as urlopen,
        pytest.raises(OSError, match="network down"),
    ):
        wikidata_generate_geo_pairs(
            store=_make_mock_store({}), languages=["en"], cache_dir=tmp_path
        )

    assert urlopen.call_count > 1
    assert list(tmp_path.iterdir()) == []


def test_wikidata_client_error_is_not_retried() -> None:
    error = urllib.error.HTTPError("http://wdqs", 400, "Bad Request", {}, None)  # type: ignore[arg-type]  # urllib accepts a plain dict of headers
    with (
        error,
        patch(_WIKIDATA_SLEEP),
        patch(_WIKIDATA_URLOPEN, side_effect=error) as urlopen,
        pytest.raises(urllib.error.HTTPError),
    ):
        wikidata_generate_geo_pairs(store=_make_mock_store({}), languages=["en"])

    assert urlopen.call_count == 1


def test_wikidata_unreadable_cache_is_fetched_again(tmp_path: Path) -> None:
    store = _make_mock_store({})
    with (
        patch(_WIKIDATA_SLEEP),
        patch(_WIKIDATA_URLOPEN, side_effect=lambda *_, **__: _sparql_response_cm([])),
    ):
        wikidata_generate_geo_pairs(store=store, languages=["en"], cache_dir=tmp_path)
        cached = sorted(tmp_path.iterdir())
        cached[0].write_text("[{", encoding="utf-8")
        wikidata_generate_geo_pairs(store=store, languages=["en"], cache_dir=tmp_path)

    assert [json.loads(path.read_text()) for path in cached] == [[]] * len(cached)


@pytest.mark.parametrize(
    ("zip_bytes", "countries", "error"),
    [
        (b"not a zip", [("gb", "2635167")], zipfile.BadZipFile),
        (None, [], ValueError),
    ],
    ids=["broken_zip", "no_countries"],
)
def test_geonames_unreadable_file_raises(
    tmp_path: Path,
    zip_bytes: bytes | None,
    countries: list[tuple[str, str]],
    error: type[Exception],
) -> None:
    zip_path = _build_geonames_zip(tmp_path, [["1", "2635167", "en", "Britain"]])
    if zip_bytes is not None:
        zip_path.write_bytes(zip_bytes)
    info_path = _build_country_info(tmp_path, countries)

    with (
        patch("pooch.retrieve", side_effect=[str(zip_path), str(info_path)]),
        pytest.raises(error),
    ):
        geonames_generate_geo_pairs(store=_make_mock_store({}), languages=["en"])
