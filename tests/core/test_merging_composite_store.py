"""Tests for MergingCompositeStore."""

from datetime import date
from pathlib import Path

import pytest

from resolvekit.core.linking import BaseNormalizer
from resolvekit.core.model.entity import (
    CodeRecord,
    EntityRecord,
    NameRecord,
)
from resolvekit.core.store import EntityStore, SQLiteEntityStore
from resolvekit.core.store.merging import MergingCompositeStore, OverlayPolicy
from resolvekit.core.store.sqlite import SQLiteTuning
from resolvekit.shared import BaseDataPackBuilder


class MockNormalizer:
    """Mock normalizer for testing."""

    def normalize_name(self, value: str) -> str:
        return value.lower().strip()

    def normalize_code(self, system: str, value: str) -> str:
        return value.upper().strip()


class MockStore(EntityStore):
    """Mock EntityStore for testing."""

    def __init__(self, entities: dict[str, EntityRecord] | None = None):
        self._entities = entities or {}
        self._codes: dict[str, list[str]] = {}
        self._relations: dict[tuple[str, str | None], list[str]] = {}

    def add_entity(self, entity: EntityRecord) -> None:
        self._entities[entity.entity_id] = entity
        for code in entity.codes:
            key = f"{code.system}:{code.value_norm}"
            if key not in self._codes:
                self._codes[key] = []
            self._codes[key].append(entity.entity_id)

    def add_relations(
        self,
        entity_id: str,
        targets: list[str],
        *,
        relation_type: str = "contained_in",
    ) -> None:
        self._relations[(entity_id, relation_type)] = list(targets)

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        return self._entities.get(entity_id)

    def lookup_code(self, system: str, value_norm: str) -> list[str]:
        key = f"{system}:{value_norm}"
        return self._codes.get(key, [])

    def lookup_name_exact(
        self, value_norm: str, name_kinds: set[str] | None = None
    ) -> list[str]:
        return []

    def search_fulltext(
        self, query_norm: str, fields: set[str] | None = None, limit: int = 10
    ) -> list[tuple[str, float, int]]:
        return []

    def bulk_get_entities(self, entity_ids: list[str]) -> dict[str, EntityRecord]:
        return {eid: e for eid, e in self._entities.items() if eid in entity_ids}

    def get_relations(
        self, entity_id: str, relation_type: str | None = None
    ) -> list[str]:
        return self._relations.get((entity_id, relation_type), [])


class TestMergingCompositeStore:
    """Tests for MergingCompositeStore."""

    def test_get_entity_merges_base_and_overlay(self):
        """get_entity merges entity from all stores."""
        from resolvekit.core.store.merging import MergingCompositeStore

        base_entity = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="France",
            canonical_name_norm="france",
            attributes={"population": 65000000},
        )

        overlay_entity = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="French Republic",
            canonical_name_norm="french republic",
            attributes={"gdp_usd": 2700000000000},
        )

        base_store = MockStore()
        base_store.add_entity(base_entity)

        overlay_store = MockStore()
        overlay_store.add_entity(overlay_entity)

        # Base first, overlays after (in precedence order)
        store = MergingCompositeStore(
            stores=[base_store, overlay_store],
            normalizer=MockNormalizer(),
        )

        merged = store.get_entity("geo/FRA")

        assert merged is not None
        assert merged.canonical_name == "French Republic"  # Overlay wins
        assert merged.attributes["population"] == 65000000  # From base
        assert merged.attributes["gdp_usd"] == 2700000000000  # From overlay

    def test_get_entity_returns_none_if_not_found(self):
        """get_entity returns None if entity not in any store."""
        from resolvekit.core.store.merging import MergingCompositeStore

        store = MergingCompositeStore(
            stores=[MockStore()],
            normalizer=MockNormalizer(),
        )

        assert store.get_entity("nonexistent") is None

    def test_get_entity_single_store_no_merge(self):
        """get_entity with single store returns entity unchanged."""
        from resolvekit.core.store.merging import MergingCompositeStore

        entity = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="France",
            canonical_name_norm="france",
        )

        base_store = MockStore()
        base_store.add_entity(entity)

        store = MergingCompositeStore(
            stores=[base_store],
            normalizer=MockNormalizer(),
        )

        result = store.get_entity("geo/FRA")
        assert result is not None
        assert result.entity_id == "geo/FRA"

    def test_get_entity_merges_names_from_all_stores(self):
        """get_entity merges names from all stores with dedup."""
        from resolvekit.core.store.merging import MergingCompositeStore

        base_entity = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="France",
            canonical_name_norm="france",
            names=[
                NameRecord(
                    value="France", value_norm="france", kind="canonical", lang="en"
                ),
            ],
        )

        overlay_entity = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="France",
            canonical_name_norm="france",
            names=[
                NameRecord(
                    value="République française",
                    value_norm="république française",
                    kind="official",
                    lang="fr",
                ),
            ],
        )

        base_store = MockStore()
        base_store.add_entity(base_entity)

        overlay_store = MockStore()
        overlay_store.add_entity(overlay_entity)

        store = MergingCompositeStore(
            stores=[base_store, overlay_store],
            normalizer=MockNormalizer(),
        )

        merged = store.get_entity("geo/FRA")
        assert merged is not None
        assert len(merged.names) == 2

    def test_get_entity_merges_codes_from_all_stores(self):
        """get_entity merges codes from all stores with dedup."""
        from resolvekit.core.store.merging import MergingCompositeStore

        base_entity = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="France",
            canonical_name_norm="france",
            codes=[
                CodeRecord(system="iso3", value="FRA", value_norm="FRA"),
            ],
        )

        overlay_entity = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="France",
            canonical_name_norm="france",
            codes=[
                CodeRecord(system="geonameid", value="3017382", value_norm="3017382"),
            ],
        )

        base_store = MockStore()
        base_store.add_entity(base_entity)

        overlay_store = MockStore()
        overlay_store.add_entity(overlay_entity)

        store = MergingCompositeStore(
            stores=[base_store, overlay_store],
            normalizer=MockNormalizer(),
        )

        merged = store.get_entity("geo/FRA")
        assert merged is not None
        assert len(merged.codes) == 2

    def test_bulk_get_entities_merges_all(self):
        """bulk_get_entities merges entities from all stores."""
        from resolvekit.core.store.merging import MergingCompositeStore

        base_entity = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="France",
            canonical_name_norm="france",
            attributes={"population": 65000000},
        )

        overlay_entity = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="French Republic",
            canonical_name_norm="french republic",
            attributes={"gdp_usd": 2700000000000},
        )

        base_store = MockStore()
        base_store.add_entity(base_entity)

        overlay_store = MockStore()
        overlay_store.add_entity(overlay_entity)

        store = MergingCompositeStore(
            stores=[base_store, overlay_store],
            normalizer=MockNormalizer(),
        )

        results = store.bulk_get_entities(["geo/FRA"])
        assert "geo/FRA" in results
        assert results["geo/FRA"].canonical_name == "French Republic"

    def test_lookup_code_merges_results(self):
        """lookup_code merges IDs from all stores."""
        from resolvekit.core.store.merging import MergingCompositeStore

        base_entity = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="France",
            canonical_name_norm="france",
            codes=[CodeRecord(system="iso3", value="FRA", value_norm="FRA")],
        )

        base_store = MockStore()
        base_store.add_entity(base_entity)

        overlay_store = MockStore()  # Empty

        store = MergingCompositeStore(
            stores=[base_store, overlay_store],
            normalizer=MockNormalizer(),
        )

        ids = store.lookup_code("iso3", "FRA")
        assert ids == ["geo/FRA"]

    def test_multiple_overlays_merge_in_order(self):
        """Multiple overlays merge in precedence order."""
        from resolvekit.core.store.merging import MergingCompositeStore

        base = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="France",
            canonical_name_norm="france",
            attributes={"population": 60000000},
        )

        overlay1 = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="France",
            canonical_name_norm="france",
            attributes={"population": 65000000, "area_km2": 643801},
        )

        overlay2 = EntityRecord(
            entity_id="geo/FRA",
            entity_type="geo.country",
            canonical_name="French Republic",
            canonical_name_norm="french republic",
            attributes={"population": 68000000},
        )

        base_store = MockStore()
        base_store.add_entity(base)

        overlay1_store = MockStore()
        overlay1_store.add_entity(overlay1)

        overlay2_store = MockStore()
        overlay2_store.add_entity(overlay2)

        # Order: base, overlay1, overlay2 (later has higher precedence)
        store = MergingCompositeStore(
            stores=[base_store, overlay1_store, overlay2_store],
            normalizer=MockNormalizer(),
        )

        merged = store.get_entity("geo/FRA")
        assert merged is not None
        assert merged.canonical_name == "French Republic"  # From overlay2
        assert merged.attributes["population"] == 68000000  # From overlay2
        assert merged.attributes["area_km2"] == 643801  # From overlay1

    def test_entity_only_in_overlay_returned(self):
        """Entity only in overlay store is returned."""
        from resolvekit.core.store.merging import MergingCompositeStore

        overlay_entity = EntityRecord(
            entity_id="geo/NEW",
            entity_type="geo.country",
            canonical_name="New Country",
            canonical_name_norm="new country",
        )

        base_store = MockStore()  # Empty
        overlay_store = MockStore()
        overlay_store.add_entity(overlay_entity)

        store = MergingCompositeStore(
            stores=[base_store, overlay_store],
            normalizer=MockNormalizer(),
        )

        result = store.get_entity("geo/NEW")
        assert result is not None
        assert result.canonical_name == "New Country"

    def test_get_relations_merges_base_and_overlay(self):
        """get_relations merges relation targets across stores."""
        from resolvekit.core.store.merging import MergingCompositeStore

        base_store = MockStore()
        base_store.add_entity(
            EntityRecord(
                entity_id="city/PAR",
                entity_type="geo.city",
                canonical_name="Paris",
                canonical_name_norm="paris",
            )
        )
        base_store.add_relations("city/PAR", ["admin1/FR-IDF"])

        overlay_store = MockStore()
        overlay_store.add_entity(
            EntityRecord(
                entity_id="city/PAR",
                entity_type="geo.city",
                canonical_name="Paris",
                canonical_name_norm="paris",
            )
        )
        overlay_store.add_relations("city/PAR", ["country/FRA"])

        store = MergingCompositeStore(
            stores=[base_store, overlay_store],
            normalizer=MockNormalizer(),
        )

        assert store.get_relations("city/PAR", "contained_in") == [
            "admin1/FR-IDF",
            "country/FRA",
        ]


def test_overlay_names_keep_homonyms_case_and_merged_types(tmp_path: Path) -> None:
    with BaseDataPackBuilder(output_dir=tmp_path / "base") as builder:
        base_path = builder.create_database()
        builder.add_entity("shared", "geo.country", "Country", "country")
        builder.add_entity("other", "geo.country", "Other", "other")
        builder.add_name("shared", "alias", "ABC", "abc")
        builder.add_name("other", "alias", "ABC", "abc")
        builder.finalize()
    with BaseDataPackBuilder(output_dir=tmp_path / "overlay") as builder:
        overlay_path = builder.create_database()
        builder.add_entity("shared", "geo.city", "Country", "country")
        builder.add_entity("blocked", "geo.country", "Blocked", "blocked")
        builder.add_name("shared", "alias", "ABC", "abc", lang="en")
        builder.add_name("shared", "alias", "Abc", "abc", lang="fr")
        builder.add_name("shared", "alias", "Island Country", "island country")
        builder.finalize()

    tuning = SQLiteTuning(pool_size=1)
    store = MergingCompositeStore(
        [
            SQLiteEntityStore(base_path, tuning=tuning),
            SQLiteEntityStore(overlay_path, tuning=tuning),
        ],
        BaseNormalizer(),
        [None, OverlayPolicy()],
    )
    try:
        assert store.all_entity_ids() == {"shared", "other"}
        countries = frozenset({"geo.country"})
        cities = frozenset({"geo.city"})
        assert sorted(row for row in store.iter_names() if row[0] == "abc") == [
            ("abc", "other"),
            ("abc", "shared"),
        ]
        assert sorted(
            row
            for row in store.iter_names(
                entity_type_prefixes=countries, with_name_meta=True
            )
            if row[0] == "abc"
        ) == [
            ("abc", "other", "alias", "ABC"),
            ("abc", "shared", "alias", "ABC"),
            ("abc", "shared", "alias", "Abc"),
        ]
        assert list(store.iter_names(entity_type_prefixes=cities)) == []
        suggest_names = list(
            store.iter_suggest_names(
                entity_type_prefixes=countries, entity_type_exclude_prefixes=cities
            )
        )
        assert suggest_names.count(("abc", "shared", "alias", False, "ABC")) == 1
        assert ("abc", "shared", "alias", False, "Abc") in suggest_names
        assert (
            list(store.iter_suggest_names(entity_type_exclude_prefixes=countries)) == []
        )
        assert store.search_token_infix("island", entity_type_prefixes=cities) == []
        assert (
            store.search_token_infix("island", entity_type_prefixes=countries)[0][0]
            == "shared"
        )
        assert (
            store.search_token_infix(
                "island", entity_type_prefixes=frozenset({"GEO.COUNTR_"})
            )[0][0]
            == "shared"
        )
        assert store.list_entities_by_type("geo.city") == []
        assert {e.entity_id for e in store.list_entities_by_type("geo.country")} == {
            "shared",
            "other",
        }
        assert store.relation_types() == frozenset()
    finally:
        store.close()


def test_overlay_relation_precedence_and_visible_endpoints(tmp_path: Path) -> None:
    with BaseDataPackBuilder(output_dir=tmp_path / "base") as builder:
        base_path = builder.create_database()
        builder.add_entity("member", "geo.country", "Member", "member")
        builder.add_entity("group", "geo.group", "Group", "group")
        builder.add_relation("member", "member_of", "group")
        builder.add_relation("member", "member_of", "missing")
        builder.finalize()
    with BaseDataPackBuilder(output_dir=tmp_path / "overlay") as builder:
        overlay_path = builder.create_database()
        builder.add_entity("member", "geo.country", "Member", "member")
        builder.add_entity("blocked", "geo.group", "Blocked", "blocked")
        builder.add_relation("member", "member_of", "group", valid_until="2025-01-01")
        builder.add_relation("member", "member_of", "blocked")
        builder.add_relation("blocked", "member_of", "group")
        builder.finalize()

    base = SQLiteEntityStore(base_path)
    store = MergingCompositeStore(
        [base, SQLiteEntityStore(overlay_path)],
        BaseNormalizer(),
        [None, OverlayPolicy()],
    )
    try:
        before, expiry = date(2024, 12, 31), date(2025, 1, 1)
        assert base.get_reverse_relations("group", "member_of", as_of=expiry) == [
            "member"
        ]
        assert store.get_reverse_relations("group", "member_of", as_of=before) == [
            "member"
        ]
        assert store.get_reverse_relations("group", "member_of", as_of=expiry) == []
        assert store.get_reverse_relations("group", "member_of") == ["member"]
        assert store.get_relations_as_of("member", "member_of", before) == [
            "group",
            "missing",
        ]
        assert store.get_relations_as_of("member", "member_of", expiry) == ["missing"]
        assert store.get_relations("member") == ["group", "missing"]
        assert store.get_relations("blocked") == []
        assert store.get_reverse_relations("missing", "member_of") == ["member"]
        assert store.relation_types() == frozenset({"member_of"})
    finally:
        store.close()


@pytest.mark.parametrize(
    "method", ["search_fulltext", "search_prefix", "search_token_infix"]
)
def test_overlay_search_refills_blocked_and_duplicate_hits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    with BaseDataPackBuilder(output_dir=tmp_path / "base") as builder:
        base_path = builder.create_database()
        builder.add_entity("first", "geo.country", "First", "first")
        builder.add_entity("next", "geo.country", "Next", "next")
        builder.finalize()
    with BaseDataPackBuilder(output_dir=tmp_path / "overlay") as builder:
        overlay_path = builder.create_database()
        builder.add_entity("blocked", "geo.country", "Blocked", "blocked")
        builder.add_entity("first", "geo.country", "First", "first")
        builder.add_entity("next", "geo.country", "Next", "next")
        builder.finalize()

    base, overlay = SQLiteEntityStore(base_path), SQLiteEntityStore(overlay_path)
    monkeypatch.setattr(base, method, lambda *args, **kwargs: [("first", 1.0, 1)])

    def overlay_search(*args, **kwargs):
        limit = kwargs["limit"] if "limit" in kwargs else args[-1]
        return [("blocked", 1.0, 1), ("first", 0.9, 2), ("next", 0.8, 3)][:limit]

    monkeypatch.setattr(overlay, method, overlay_search)
    store = MergingCompositeStore(
        [base, overlay], BaseNormalizer(), [None, OverlayPolicy()]
    )
    try:
        args = ("test", "name") if method == "search_prefix" else ("test",)
        assert getattr(store, method)(*args, limit=2) == [
            ("first", 1.0, 1),
            ("next", 0.8, 3),
        ]
    finally:
        store.close()


def test_filtered_phrase_does_not_hide_reordered_token_match(tmp_path: Path) -> None:
    with BaseDataPackBuilder(output_dir=tmp_path / "base") as builder:
        base_path = builder.create_database()
        builder.add_entity("visible", "org.company", "Original", "original")
        builder.finalize()
    with BaseDataPackBuilder(output_dir=tmp_path / "overlay") as builder:
        overlay_path = builder.create_database()
        builder.add_entity("visible", "org.company", "Delta Alpha", "delta alpha")
        builder.add_entity("blocked", "org.company", "Alpha Delta", "alpha delta")
        builder.finalize()

    overlay = SQLiteEntityStore(overlay_path)
    store = MergingCompositeStore(
        [SQLiteEntityStore(base_path), overlay],
        BaseNormalizer(),
        [None, OverlayPolicy()],
    )
    try:
        assert [hit[0] for hit in overlay.search_fulltext("alpha delta")] == ["blocked"]
        assert [hit[0] for hit in store.search_fulltext("alpha delta", limit=1)] == [
            "visible"
        ]
    finally:
        store.close()
