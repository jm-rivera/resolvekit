"""Regression tests for name retrieval and the ranked resolution paths."""

from resolvekit import Resolver
from resolvekit._core.model import MatchClass
from resolvekit.specs import Column


def test_fts_name_search_excludes_identifier_tokens():
    with Resolver.from_records(
        [{"id": "Bramble", "name": "Amber Field"}],
        name="name",
        id="id",
        cache=False,
        warm=False,
    ) as resolver:
        store = resolver._runner.store_for_domain("custom")
        assert store.search_fulltext("bramble") == []
        assert store.search_prefix("bram", "name") == []
        assert store.search_token_infix("bramble") == []
        assert resolver.suggest("Bram", fuzzy="never") == []


def test_suggest_ranks_name_prefix_over_interior_token():
    with Resolver.from_records(
        [{"name": "North Apple"}, {"name": "Apple Cross"}],
        name="name",
        cache=False,
        warm=False,
    ) as resolver:
        assert [
            (hit.canonical_name, hit.match_class)
            for hit in resolver.suggest(
                "App",
                fuzzy="never",
            )
        ] == [
            ("Apple Cross", MatchClass.EXACT_PREFIX),
            ("North Apple", MatchClass.TOKEN_PREFIX),
        ]


def test_suggest_limits_only_after_literal_dotted_type_scope():
    rows = [
        {"id": f"a{i:02}", "name": f"Alpine {i:02}", "kind": "custom.route2"}
        for i in range(75)
    ]
    rows.append({"id": "winner", "name": "Alpine Trail", "kind": "custom.route.child"})
    with Resolver.from_records(
        rows,
        name="name",
        id="id",
        entity_type=Column("kind"),
        cache=False,
        warm=False,
    ) as resolver:
        for prefix in ("Alp", "Alpine"):
            for fuzzy in ("never", "auto"):
                hits = resolver.suggest(
                    prefix, entity_type="custom.route", top_k=1, fuzzy=fuzzy
                )
                assert [(hit.entity_id, hit.match_class) for hit in hits] == [
                    ("custom/winner", MatchClass.EXACT_PREFIX),
                ]


def test_search_keeps_ambiguity_tail_and_snap_limits_to_allowed_ids():
    rows = [
        {"id": f"a{i:02}", "name": f"Alpine {i:02}", "alias": "Amber Trail"}
        for i in range(75)
    ]
    with Resolver.from_records(
        rows,
        name="name",
        id="id",
        aliases="alias",
        warm=False,
        cache=False,
    ) as resolver:
        assert len(resolver.resolve("Amber Trail", to=None).candidates) == 5
        assert len(resolver.diagnostics.search("Amber Trail", top_k=25)) == 25
        for candidate in ("custom/a20", "custom/a74"):
            assert (
                resolver.snap(query="Amber Trail", candidates=[candidate]) == candidate
            )


def test_scoped_snap_applies_fts_budget_after_candidate_filter():
    from resolvekit.capabilities import FullTextSearch

    rows = [{"id": f"a{i:02}", "name": f"Amber Trail {i:02}"} for i in range(75)]
    with Resolver.from_records(
        rows,
        name="name",
        id="id",
        capabilities=[FullTextSearch()],
        warm=False,
        cache=False,
    ) as resolver:
        hit = "custom/a74"
        assert hit not in {
            hit.entity_id
            for hit in resolver.diagnostics.search("Amber Trail", top_k=75)
        }
        assert (
            resolver.snap(query="Amber Trail", candidates=[hit], max_distance=1.0)
            == hit
        )


def test_scoped_snap_does_not_replace_shared_fuzzy_name_pool():
    from resolvekit.capabilities import FuzzyMatching

    with Resolver.from_records(
        [
            {"id": "amber", "name": "Amber Trail"},
            {"id": "silver", "name": "Silver Creek"},
        ],
        name="name",
        id="id",
        capabilities=[FuzzyMatching()],
        warm=False,
        cache=False,
    ) as resolver:
        assert (
            resolver.snap(query="Ambr Trail", candidates=["custom/amber"])
            == "custom/amber"
        )
        assert resolver.resolve_id("Silvr Creek") == "custom/silver"
        assert resolver.snap(query="Ambr Trail", candidates=["custom/silver"]) is None


def test_scoped_overlay_prefix_uses_first_visible_type():
    from resolvekit._core.linking import BaseNormalizer
    from resolvekit._core.store.merging import MergingCompositeStore, OverlayPolicy

    with (
        Resolver.from_records(
            [{"id": "winner", "name": "Brimstone", "kind": "custom.route.child"}],
            name="name",
            id="id",
            entity_type=Column("kind"),
            warm=False,
            cache=False,
        ) as base,
        Resolver.from_records(
            [
                *(
                    {"id": f"a{i:02}", "name": f"Alpine {i:02}", "kind": "custom.route"}
                    for i in range(75)
                ),
                {"id": "winner", "name": "Alpine Trail", "kind": "custom.route2"},
            ],
            name="name",
            id="id",
            entity_type=Column("kind"),
            warm=False,
            cache=False,
        ) as overlay,
    ):
        store = MergingCompositeStore(
            [
                base._runner.store_for_domain("custom"),
                overlay._runner.store_for_domain("custom"),
            ],
            BaseNormalizer(),
            [None, OverlayPolicy(allow_new_entities=False)],
        )
        assert [
            hit[0]
            for hit in store._search_suggest_prefix(
                "alp", frozenset({"custom.route"}), 1
            )
        ] == [
            "custom/winner",
        ]
        assert (
            store._search_suggest_prefix("alp", frozenset({"custom.route2"}), 1) == []
        )


def test_legacy_and_new_fts_name_scores_are_independent_of_identifier_matches(tmp_path):
    import sqlite3
    from contextlib import closing

    from resolvekit._core.store.sqlite import SQLiteEntityStore
    from resolvekit._core.store.sqlite_helpers import ensure_sqlite_schema, rebuild_fts

    def scores(*, legacy):
        path = tmp_path / ("legacy.sqlite" if legacy else "new.sqlite")
        ensure_sqlite_schema(path)
        ids = ["custom/a", "custom/a-very-long-id-with-many-tokens"]
        with closing(sqlite3.connect(path)) as conn:
            if legacy:
                conn.execute("DROP TABLE names_fts")
                conn.execute(
                    "CREATE VIRTUAL TABLE names_fts USING fts5("
                    "entity_id, value_norm, content='names', content_rowid='rowid')"
                )
            conn.executemany(
                "INSERT INTO entities(entity_id, entity_type, canonical_name, canonical_name_norm)"
                " VALUES (?, 'custom', 'Amber Trail', 'amber trail')",
                [(entity_id,) for entity_id in ids],
            )
            conn.executemany(
                "INSERT INTO names(entity_id, name_kind, value, value_norm, lang, script)"
                " VALUES (?, 'canonical', 'Amber Trail', 'amber trail', 'en', 'Latn')",
                [(entity_id,) for entity_id in ids],
            )
            conn.commit()
        rebuild_fts(path)
        with closing(SQLiteEntityStore(path)) as store:
            assert store.search_fulltext("tokens") == []
            assert store.search_prefix("tok", "name") == []
            assert store.get_entity(ids[0]).names[0].script == "Latn"
            assert store.bulk_get_entities(ids)[ids[0]].names[0].lang == "en"
            return [score for _, score, _ in store.search_fulltext("amber")]

    legacy, new = scores(legacy=True), scores(legacy=False)
    assert len(legacy) == len(new) == 2
    assert legacy[0] != legacy[1]
    assert new[0] == new[1]


def test_leading_name_prefix_enters_pool_before_better_bm25_token_hits():
    rows = [{"id": f"a{i:02}", "name": "North Apple"} for i in range(75)]
    rows.append({"id": "winner", "name": "Apple Has a Very Long Name With Many Words"})
    with Resolver.from_records(
        rows, name="name", id="id", cache=False, warm=False
    ) as resolver:
        hit = resolver.suggest("Apple", top_k=1, fuzzy="never")[0]
        assert (hit.entity_id, hit.match_class) == (
            "custom/winner",
            MatchClass.EXACT_PREFIX,
        )


def test_snap_keeps_pack_qualification_from_resolved_labels():
    from resolvekit._core.engine.multi_runner import MultiPackRunner
    from resolvekit._core.model import EntityRecord, NameRecord
    from resolvekit._core.store import EntityStore
    from resolvekit._packs.geo.pack import GeoPack
    from resolvekit._packs.org.pack import OrgPack

    class SingleRecordStore(EntityStore):
        def __init__(self, value: str, kind: str) -> None:
            self.record = EntityRecord(
                entity_id="shared/id",
                entity_type=kind,
                canonical_name=value,
                canonical_name_norm=value.lower(),
                names=[
                    NameRecord(value=value, value_norm=value.lower(), kind="canonical")
                ],
            )

        def get_entity(self, entity_id):
            return self.record if entity_id == self.record.entity_id else None

        def bulk_get_entities(self, entity_ids):
            return (
                {self.record.entity_id: self.record}
                if self.record.entity_id in entity_ids
                else {}
            )

        def lookup_name_exact(self, value_norm, name_kinds=None):
            return (
                [self.record.entity_id]
                if value_norm == self.record.canonical_name_norm
                else []
            )

        def lookup_code(self, system, value_norm):
            return []

        def search_fulltext(self, query_norm, fields=None, limit=10):
            return []

    runner = MultiPackRunner(
        {"geo": GeoPack(), "org": OrgPack()},
        {
            "geo": SingleRecordStore("Canada", "geo.country"),
            "org": SingleRecordStore("Example Fund", "org.fund"),
        },
    )
    with Resolver(runner=runner, warm=False) as resolver:
        assert resolver.resolve("Canada").pack_id == "geo"
        assert (
            resolver.snap(query="Example Fund", candidates=["Canada"], to="name")
            is None
        )
        assert (
            resolver.snap(query="Example Fund", candidates=["shared/id"], to="name")
            == "Example Fund"
        )
        # The label names the record of one pack, and the ID those of both.
        for candidates, expected in (
            (["Canada", "shared/id", "Example Fund"], "shared/id"),
            (["Canada", "Example Fund", "shared/id"], "Example Fund"),
        ):
            # The full stop makes the query another text than the label.
            assert (
                resolver.snap(query="Example Fund.", candidates=candidates) == expected
            )


def test_scoped_overlay_fulltext_falls_back_when_only_phrase_hit_is_blocked():
    from resolvekit._core.linking import BaseNormalizer
    from resolvekit._core.store.merging import MergingCompositeStore, OverlayPolicy

    with (
        Resolver.from_records(
            [{"id": "winner", "name": "Bramble"}],
            name="name",
            id="id",
            cache=False,
            warm=False,
        ) as base,
        Resolver.from_records(
            [
                {"id": "wrong", "name": "Amber Trail West"},
                {"id": "winner", "name": "Trail Amber East"},
            ],
            name="name",
            id="id",
            cache=False,
            warm=False,
        ) as overlay,
    ):
        store = MergingCompositeStore(
            [
                base._runner.store_for_domain("custom"),
                overlay._runner.store_for_domain("custom"),
            ],
            BaseNormalizer(),
            [None, OverlayPolicy(allow_new_entities=False)],
        )
        ids = frozenset({"custom/wrong", "custom/winner"})
        assert [
            hit[0] for hit in store._search_fulltext_for_ids("amber trail", ids, 1)
        ] == [
            "custom/winner",
        ]


def test_complete_interior_word_enters_pool_before_better_bm25_partial_hits():
    rows = [{"id": f"a{i:02}", "name": "North Appleton"} for i in range(75)]
    rows.append({"id": "winner", "name": "The Apple of the Far North"})
    with Resolver.from_records(
        rows, name="name", id="id", cache=False, warm=False
    ) as resolver:
        store = resolver._runner.store_for_domain("custom")
        assert store._search_suggest_prefix("apple", None, 1)[0][0] == "custom/winner"


def test_typeahead_considers_a_better_overlay_match_after_base_fills_pool():
    rows = [{"id": f"a{i:02}", "name": "North Apple"} for i in range(75)]
    rows.append({"id": "winner", "name": "Bramble"})
    with (
        Resolver.from_records(
            rows, name="name", id="id", cache=False, warm=False
        ) as base,
        base.augment(
            [{"name": "Bramble", "alias": "Apple Has a Very Long Name"}],
            link_on=["name"],
            add_aliases=["alias"],
            cache=False,
        ) as resolver,
    ):
        hit = resolver.suggest("Apple", top_k=1, fuzzy="never")[0]
        assert (hit.entity_id, hit.match_class) == (
            "custom/winner",
            MatchClass.EXACT_PREFIX,
        )
