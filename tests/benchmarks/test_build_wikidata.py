"""Tests for benchmarks.build.wikidata.build() with the network mocked."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from benchmarks.build.sources.wikidata import build


def _make_mock_store(mapping: dict[tuple[str, str], list[str]]) -> MagicMock:
    """Build a mock EntityStore where lookup_code uses ``mapping``."""
    store = MagicMock()

    def lookup_code(system: str, value: str) -> list[str]:
        return mapping.get((system, value), [])

    store.lookup_code.side_effect = lookup_code
    return store


def _sparql_response(bindings: list[dict]) -> MagicMock:
    """Return a mock urlopen context-manager that yields a SPARQL JSON body."""
    body = json.dumps({"results": {"bindings": bindings}}).encode("utf-8")
    resp = MagicMock()
    resp.read.return_value = body
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


def _q30_binding() -> dict:
    return {
        "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q30"},
        "itemLabel": {"type": "literal", "value": "United States of America"},
        "altLabel": {"type": "literal", "value": "America"},
    }


def _q142_binding() -> dict:
    return {
        "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q142"},
        "itemLabel": {"type": "literal", "value": "France"},
    }


_BASE_STORE = {
    ("wikidata", "q30"): ["country/USA"],
    ("wikidata", "q142"): ["country/FRA"],
}


def test_build_emits_canonical_and_alias_rows() -> None:
    bindings = [_q30_binding(), _q142_binding()]
    store = _make_mock_store(_BASE_STORE)
    resp = _sparql_response(bindings)

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            return_value=resp,
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows = build(store=store, languages=["en"])

    queries = {r.text for r in rows}
    assert "United States of America" in queries
    assert "America" in queries
    assert "France" in queries

    for r in rows:
        assert r.source == "wikidata"
        assert r.entity_type == "country"
        assert r.query_id == ""
        assert len(r.expected_ids) == 1

    usa_row = next(r for r in rows if r.text == "United States of America")
    assert usa_row.expected_ids == ("country/USA",)

    fra_row = next(r for r in rows if r.text == "France")
    assert fra_row.expected_ids == ("country/FRA",)


def test_build_capabilities_for_en() -> None:
    bindings = [_q30_binding()]
    store = _make_mock_store(_BASE_STORE)
    resp = _sparql_response(bindings)

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            return_value=resp,
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows = build(store=store, languages=["en"])

    canonical = next(r for r in rows if r.text == "United States of America")
    alias = next(r for r in rows if r.text == "America")

    assert canonical.category == "canonical"
    assert canonical.capabilities == ()

    assert alias.category == "alias"
    assert alias.capabilities == ("alias",)


def test_build_capabilities_for_non_en() -> None:
    binding = {
        "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q30"},
        "itemLabel": {"type": "literal", "value": "Estados Unidos"},
        "altLabel": {"type": "literal", "value": "EE.UU."},
    }
    store = _make_mock_store(_BASE_STORE)
    resp = _sparql_response([binding])

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            return_value=resp,
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows = build(store=store, languages=["es"])

    canonical = next(r for r in rows if r.text == "Estados Unidos")
    alias = next(r for r in rows if r.text == "EE.UU.")

    assert canonical.category == "canonical"
    assert canonical.capabilities == ("multilingual",)

    assert alias.category == "alias"
    assert alias.capabilities == ("multilingual", "alias")


def test_build_skips_unmapped_qid() -> None:
    binding = {
        "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q999"},
        "itemLabel": {"type": "literal", "value": "Unknown Territory"},
    }
    store = _make_mock_store({})  # nothing mapped
    resp = _sparql_response([binding])

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            return_value=resp,
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows = build(store=store, languages=["en"])

    assert rows == []


def test_build_skips_qid_fallback_label() -> None:
    """Only canonical labels that start with 'Q' are dropped. Such altLabels are kept."""
    binding = {
        "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q12345"},
        "itemLabel": {"type": "literal", "value": "Q12345"},
        "altLabel": {"type": "literal", "value": "Q12345-alias"},
    }
    store = _make_mock_store({("wikidata", "q12345"): ["country/FAKE"]})
    resp = _sparql_response([binding])

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            return_value=resp,
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows = build(store=store, languages=["en"])

    queries = {r.text for r in rows}
    assert "Q12345" not in queries
    assert "Q12345-alias" in queries


def test_build_drops_short_code_aliases() -> None:
    """A <=3-character alphabetic altLabel (ISO-2, IOC or FIFA code) is not emitted.

    Codes such as "USA" are code lookups rather than name queries.
    """
    binding = {
        "item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q30"},
        "itemLabel": {"type": "literal", "value": "United States of America"},
        "altLabel": {"type": "literal", "value": "USA"},
    }
    store = _make_mock_store(_BASE_STORE)
    resp = _sparql_response([binding])

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            return_value=resp,
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows = build(store=store, languages=["en"])

    queries = {r.text for r in rows}
    assert "United States of America" in queries
    assert "USA" not in queries


def test_build_dedupes_on_lang_name_dcid() -> None:
    """build() queries each geo entity type, and the mock returns the same rows
    for each, so only deduplication keeps one row per name.
    """
    binding = _q30_binding()
    store = _make_mock_store(_BASE_STORE)
    resp = _sparql_response([binding])

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            return_value=resp,
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows = build(store=store, languages=["en"])

    usa_rows = [r for r in rows if r.text == "United States of America"]
    assert len(usa_rows) == 1

    usa_alias_rows = [r for r in rows if r.text == "America"]
    assert len(usa_alias_rows) == 1


def test_build_respects_limit() -> None:
    bindings = [_q30_binding(), _q142_binding()]
    store = _make_mock_store(_BASE_STORE)
    resp = _sparql_response(bindings)

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            return_value=resp,
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows = build(store=store, languages=["en"], limit=1)

    assert len(rows) == 1


def test_build_caches_fetch(tmp_path: Path) -> None:
    """A second build reads the cache and returns rows with the network down."""
    bindings = [_q30_binding()]
    store = _make_mock_store(_BASE_STORE)
    resp = _sparql_response(bindings)

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            return_value=resp,
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows_first = build(store=store, languages=["en"], cache_dir=tmp_path)

    assert len(rows_first) > 0

    cache_files = list(tmp_path.glob("wikidata_wikidata_geo_*.json"))
    assert len(cache_files) > 0

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            side_effect=OSError("no network"),
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
    ):
        rows_second = build(store=store, languages=["en"], cache_dir=tmp_path)

    assert len(rows_second) > 0
    assert {r.text for r in rows_second} == {r.text for r in rows_first}


def test_build_raises_on_query_failure(tmp_path: Path) -> None:
    store = _make_mock_store(_BASE_STORE)

    with (
        patch(
            "resolvekit.calibration.adapters._wikidata_client.urllib.request.urlopen",
            side_effect=OSError("no network"),
        ),
        patch("benchmarks.build.sources.wikidata.time.sleep"),
        pytest.raises(OSError, match="no network"),
    ):
        build(store=store, languages=["en"], cache_dir=tmp_path)

    assert list(tmp_path.iterdir()) == []
