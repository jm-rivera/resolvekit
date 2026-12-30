"""Tests for benchmarks.build.synthetic.build() with a fixed seed and a mock store."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from benchmarks.build.sources._geo_common import sample_entity_ids
from benchmarks.build.sources.synthetic import build


def _make_mock_store(entities: dict[str, str]) -> MagicMock:
    """Build a minimal mock EntityStore from {entity_id: canonical_name}."""
    from resolvekit._core.model.entity import EntityRecord

    records: dict[str, EntityRecord] = {
        eid: EntityRecord(
            entity_id=eid,
            entity_type="geo.country",
            canonical_name=cname,
            canonical_name_norm=cname.lower(),
            names=[],
        )
        for eid, cname in entities.items()
    }

    store = MagicMock()
    store.all_entity_ids.return_value = set(records.keys())
    store.bulk_get_entities.side_effect = lambda ids: {
        eid: records[eid] for eid in ids if eid in records
    }
    return store


def test_build_returns_benchmark_rows() -> None:
    store = _make_mock_store(
        {
            "country/USA": "United States of America",
            "country/GBR": "United Kingdom",
            "country/FRA": "France",
        }
    )
    rows = build(store=store, seed=42, id_prefix="country/")

    assert len(rows) > 0
    for row in rows:
        assert row.source == "synthetic"
        assert row.entity_type == "country"
        assert row.language == "en"
        assert row.expected_ids[0].startswith("country/")
        assert row.text  # non-empty string


def test_build_deterministic() -> None:
    store = _make_mock_store(
        {
            "country/USA": "United States of America",
            "country/GBR": "United Kingdom",
        }
    )
    rows_a = build(store=store, seed=42)
    rows_b = build(store=store, seed=42)
    assert [r.text for r in rows_a] == [r.text for r in rows_b]
    assert [r.expected_ids for r in rows_a] == [r.expected_ids for r in rows_b]


def test_build_different_seed_different_output() -> None:
    store = _make_mock_store(
        {
            "country/USA": "United States of America",
            "country/GBR": "United Kingdom",
            "country/FRA": "France",
            "country/DEU": "Federal Republic of Germany",
        }
    )
    rows_a = build(store=store, seed=1)
    rows_b = build(store=store, seed=2)
    assert [r.text for r in rows_a] != [r.text for r in rows_b]


def test_build_respects_limit() -> None:
    store = _make_mock_store(
        {
            "country/USA": "United States of America",
            "country/GBR": "United Kingdom",
            "country/FRA": "France",
        }
    )
    rows = build(store=store, seed=42, limit=2)
    assert len(rows) <= 2


def test_build_filters_by_id_prefix() -> None:
    store = _make_mock_store(
        {
            "country/USA": "United States of America",
            "org/WB": "World Bank",
        }
    )
    rows = build(store=store, seed=42, id_prefix="country/")
    for row in rows:
        assert row.expected_ids[0].startswith("country/")


def test_build_classifies_mutations() -> None:
    store = _make_mock_store(
        {
            "country/USA": "United States of America",
            "country/GBR": "United Kingdom",
            "country/DEU": "Federal Republic of Germany",
        }
    )
    rows = build(store=store, seed=42)
    valid_categories = {
        "typo",
        "case_noise",
        "canonical_unicode",
        "heavy_noise",
        "prefix_truncation",
    }
    valid_difficulties = {"easy", "medium", "hard"}
    for row in rows:
        assert row.category in valid_categories
        assert row.difficulty in valid_difficulties


def test_build_empty_store() -> None:
    store = _make_mock_store({})
    rows = build(store=store, seed=42)
    assert rows == []


def test_build_propagates_store_error() -> None:
    store = _make_mock_store({"country/FRA": "France"})
    store.bulk_get_entities.side_effect = sqlite3.DatabaseError("malformed")
    with pytest.raises(sqlite3.DatabaseError):
        build(store=store)


def test_sample_entity_ids_raises_without_database(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"absent\.sqlite"):
        sample_entity_ids(
            entity_types=("geo.city",),
            per_type_limits={"geo.city": 1},
            seed=1,
            db_path=tmp_path / "absent.sqlite",
        )
