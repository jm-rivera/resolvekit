"""MergingCompositeStore: single-read search, fallback trigger, relation authority."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from resolvekit._core.linking import BaseNormalizer
from resolvekit._core.store import SQLiteEntityStore
from resolvekit._core.store.merging import MergingCompositeStore, OverlayPolicy
from resolvekit._shared.build import BaseDataPackBuilder


class RecordingStore:
    """Search stub that records the limit of every search call."""

    def __init__(self, hits: list[str], types: dict[str, str]) -> None:
        self._hits = hits
        self._types = types
        self.limits: list[int] = []

    def all_entity_ids(self) -> set[str]:
        return set(self._types)

    def entity_types_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        return {eid: t for eid, t in self._types.items() if eid in entity_ids}

    def _search(self, limit: int) -> list[tuple[str, float, int]]:
        self.limits.append(limit)
        return [(eid, 1.0, rank + 1) for rank, eid in enumerate(self._hits[:limit])]

    def search_fulltext(self, query_norm, fields=None, limit=10):
        return self._search(limit)

    def search_prefix(self, query_norm, field, limit=10):
        return self._search(limit)

    def search_token_infix(self, query_norm, *, entity_type_prefixes=None, limit=10):
        return self._search(limit)


_COUNTRIES = frozenset({"geo.country"})
_SEARCHES = {
    "search_fulltext": lambda store: store.search_fulltext("x", limit=3),
    "search_prefix": lambda store: store.search_prefix("x", "name", 3),
    "search_token_infix": lambda store: store.search_token_infix("x", limit=3),
    "typed_search_token_infix": lambda store: store.search_token_infix(
        "x", entity_type_prefixes=_COUNTRIES, limit=3
    ),
}


@pytest.mark.parametrize("method", sorted(_SEARCHES))
def test_search_reads_each_store_once_padded_by_hidden_rows(method: str) -> None:
    # The base types geo/B3 as a city, so a country filter hides the
    # overlay's geo/B3 row as well as its two blocked IDs.
    base = RecordingStore(
        ["geo/B0"],
        {
            "geo/B0": "geo.country",
            "geo/B1": "geo.country",
            "geo/B2": "geo.country",
            "geo/B3": "geo.city",
        },
    )
    overlay_ids = ["geo/X0", "geo/X1", "geo/B3", "geo/B1", "geo/B2"]
    overlay = RecordingStore(overlay_ids, dict.fromkeys(overlay_ids, "geo.country"))
    store = MergingCompositeStore(
        [base, overlay],  # ty: ignore[invalid-argument-type]
        BaseNormalizer(),
        [None, OverlayPolicy()],
    )

    results = _SEARCHES[method](store)

    typed = method == "typed_search_token_infix"
    assert base.limits == [3]
    assert overlay.limits == [3 + (3 if typed else 2)]
    assert [hit[0] for hit in results] == (
        ["geo/B0", "geo/B1", "geo/B2"] if typed else ["geo/B3", "geo/B1", "geo/B2"]
    )


def _build(path: Path, entities: list[tuple[str, str]], relations=()) -> Path:
    with BaseDataPackBuilder(output_dir=path) as builder:
        db_path = builder.create_database()
        for entity_id, name in entities:
            builder.add_entity(entity_id, "org.company", name, name.lower())
        for source, target, valid_until in relations:
            builder.add_relation(source, "member_of", target, valid_until=valid_until)
        builder.finalize()
    return db_path


_BASE = [("phrase", "Alpha Delta"), ("tokens", "Delta Alpha")]


@pytest.mark.parametrize(
    ("overlays", "expected"),
    [
        # Copies of the base answer as the base does, also when the second
        # copy's phrase hit was already supplied by the first.
        ([_BASE, _BASE], ["phrase"]),
        # The only phrase hit is blocked, so the token match must still come.
        (
            [[("blocked", "Alpha Delta"), ("tokens", "Delta Alpha")]],
            ["phrase", "tokens"],
        ),
    ],
    ids=["copied-overlays", "blocked-phrase-control"],
)
def test_fulltext_fallback_runs_only_when_no_phrase_hit_is_visible(
    tmp_path: Path, overlays: list[list[tuple[str, str]]], expected: list[str]
) -> None:
    base = SQLiteEntityStore(_build(tmp_path / "base", _BASE))
    store = MergingCompositeStore(
        [
            base,
            *(
                SQLiteEntityStore(_build(tmp_path / f"overlay{n}", entities))
                for n, entities in enumerate(overlays)
            ),
        ],
        BaseNormalizer(),
        [None, *(OverlayPolicy() for _ in overlays)],
    )
    try:
        assert [hit[0] for hit in base.search_fulltext("alpha delta")] == ["phrase"]
        assert [hit[0] for hit in store.search_fulltext("alpha delta")] == expected
    finally:
        store.close()


@pytest.mark.parametrize(
    ("writer", "kept"),
    [("base", True), ("open_overlay", True), ("restricted_overlay", False)],
)
def test_relation_to_unknown_endpoint_needs_writer_authority(
    tmp_path: Path, writer: str, kept: bool
) -> None:
    edge = [("member", "missing", None)]
    entities = [("member", "Member")]
    base_path = _build(tmp_path / "base", entities, edge if writer == "base" else ())
    overlay_path = _build(
        tmp_path / "overlay", entities, () if writer == "base" else edge
    )
    store = MergingCompositeStore(
        [SQLiteEntityStore(base_path), SQLiteEntityStore(overlay_path)],
        BaseNormalizer(),
        [None, OverlayPolicy(allow_new_entities=writer == "open_overlay")],
    )
    try:
        expected = ["missing"] if kept else []
        assert store.get_relations("member", "member_of") == expected
        assert (
            store.get_relations_as_of("member", "member_of", date(2024, 1, 1))
            == expected
        )
        assert store.get_reverse_relations("missing", "member_of") == (
            ["member"] if kept else []
        )
    finally:
        store.close()


def test_dropped_restricted_edge_does_not_shadow_base_edge(tmp_path: Path) -> None:
    entities = [("member", "Member")]
    base_path = _build(tmp_path / "base", entities, [("member", "missing", None)])
    overlay_path = _build(
        tmp_path / "overlay", entities, [("member", "missing", "2025-01-01")]
    )
    store = MergingCompositeStore(
        [SQLiteEntityStore(base_path), SQLiteEntityStore(overlay_path)],
        BaseNormalizer(),
        [None, OverlayPolicy()],
    )
    try:
        after_expiry = date(2025, 6, 1)
        assert store.get_relations_as_of("member", "member_of", after_expiry) == [
            "missing"
        ]
        assert store.get_reverse_relations(
            "missing", "member_of", as_of=after_expiry
        ) == ["member"]
    finally:
        store.close()


class _CountedRow(tuple):
    """Tuple that counts its live instances, to detect retained rows."""

    live = 0
    peak = 0

    def __new__(cls, *values):
        row = super().__new__(cls, values)
        cls.live += 1
        cls.peak = max(cls.peak, cls.live)
        return row

    def __del__(self):
        type(self).live -= 1


class _LazySuggestStore:
    def __init__(self, count: int) -> None:
        self._types = {f"geo/B{i}": "geo.country" for i in range(count)}

    def all_entity_ids(self) -> set[str]:
        return set(self._types)

    def entity_types_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        return {eid: t for eid, t in self._types.items() if eid in entity_ids}

    def iter_suggest_names(
        self, *, entity_type_prefixes=None, entity_type_exclude_prefixes=None
    ):
        for i in range(len(self._types)):
            yield _CountedRow(f"name {i}", f"geo/B{i}", "alias", False, f"Name {i}")


def test_typed_suggest_names_do_not_retain_base_rows() -> None:
    _CountedRow.live = _CountedRow.peak = 0
    overlay = _LazySuggestStore(2)
    store = MergingCompositeStore(
        [_LazySuggestStore(1000), overlay],  # ty: ignore[invalid-argument-type]
        BaseNormalizer(),
        [None, OverlayPolicy()],
    )

    yielded = sum(
        1 for _row in store.iter_suggest_names(entity_type_prefixes=_COUNTRIES)
    )

    assert yielded == 1000
    assert _CountedRow.peak < 10
