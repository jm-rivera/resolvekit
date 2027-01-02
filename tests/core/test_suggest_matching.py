"""suggest() match classes, and the narrow store read behind them."""

import sqlite3
from contextlib import closing

import pytest

from resolvekit import Resolver
from resolvekit._core._retrieval_health import NO_FAILURES, retrieval_failures
from resolvekit._core.engine import suggest_rank
from resolvekit._core.engine.multi_runner import MultiPackRunner
from resolvekit._core.engine.suggest_rank import name_match
from resolvekit._core.linking import BaseNormalizer
from resolvekit._core.model import MatchClass, ReasonCode
from resolvekit._core.store import sqlite as sqlite_store
from resolvekit._core.store.interface import EntityStore
from resolvekit._core.store.merging import MergingCompositeStore
from resolvekit._core.store.sqlite import SQLiteEntityStore
from resolvekit._core.store.sqlite_helpers import ensure_sqlite_schema, rebuild_fts
from resolvekit._core.util.normalization import match_text
from resolvekit._packs.geo import GeoPack
from resolvekit._packs.org import OrgPack
from resolvekit.specs import Column
from tests.conftest import single_pack_runner


def _count_fuzzy_calls(monkeypatch):
    calls = []
    original = suggest_rank.fuzzy_matches

    def counted(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(suggest_rank, "fuzzy_matches", counted)
    return calls


def _resolver(rows, **options):
    return Resolver.from_records(
        rows, name="name", id="id", cache=False, warm=False, **options
    )


@pytest.mark.parametrize("fuzzy", ["never", "auto"])
@pytest.mark.parametrize(
    ("name", "query"),
    [
        ("St. Louis", "st louis"),
        ("St Louis", "st. louis"),
        ("Saint-Denis", "saint denis"),
        ("Saint-Denis", "saint de"),
        ("Guinea - Bissau", "guinea bissau"),
        ("Côte d'Ivoire", "cote d ivoire"),
    ],
)
def test_suggest_ignores_punctuation_and_spacing(name, query, fuzzy):
    with _resolver(
        [{"id": "a", "name": name, "kind": "geo.city"}], entity_type=Column("kind")
    ) as resolver:
        hits = resolver.suggest(query, entity_type="geo.city", fuzzy=fuzzy)
        assert [(hit.canonical_name, hit.match_class) for hit in hits] == [
            (name, MatchClass.EXACT_PREFIX)
        ]


@pytest.mark.parametrize(
    ("name", "query"),
    [
        ("\u0625\u064a\u0631\u0627\u0646", "\u0627\u064a\u0631"),
        ("\u0627\u0644\u0623\u0631\u062f\u0646", "\u0627\u0644\u0627\u0631"),
        # Teh marbuta typed as heh, and alef maksura as yeh.
        ("\u062c\u0632\u064a\u0631\u0629 \u0645\u0648\u0633\u0649",) * 2,
        (
            "\u062c\u0632\u064a\u0631\u0629 \u0645\u0648\u0633\u0649",
            "\u062c\u0632\u064a\u0631\u0647 \u0645\u0648\u0633\u064a",
        ),
        # Yeh with hamza typed as yeh, and waw with hamza as waw.
        (
            "\u0627\u0644\u062c\u0632\u0627\u0626\u0631",
            "\u0627\u0644\u062c\u0632\u0627\u064a",
        ),
        ("\u0645\u0624\u062a\u0645\u0631", "\u0645\u0648\u062a"),
        # A word written against a digit.
        ("6\u0623\u0643\u062a\u0648\u0628\u0631", "6\u0627\u0643\u062a"),
    ],
)
def test_suggest_and_resolve_read_arabic_as_people_type_it(name, query):
    with _resolver([{"id": "a", "name": name}, {"id": "b", "name": "Other"}]) as own:
        hits = own.suggest(query, fuzzy="never")
        assert [(hit.match_class, hit.highlight_ranges) for hit in hits] == [
            (MatchClass.EXACT_PREFIX, [(0, len(query))])
        ]
        if len(query) == len(name):
            assert own.resolve(query).entity_id == hits[0].entity_id


def test_suggest_with_many_arabic_letters_that_fold_together_ends():
    with _resolver([{"id": "a", "name": "\u0622" * 12}]) as own:
        assert own.suggest("\u0627" * 12, fuzzy="never")
        assert own.suggest("\u0627" * 400, fuzzy="never") == []
        store = own._runner.store_for_domain("custom")
        with pytest.raises(TimeoutError):
            store._suggest_matches("\u0627", None, 50, deadline=0.0)


def test_suggest_finds_an_arabic_phrase_among_names_that_hold_its_words_apart():
    island, islands = "\u062c\u0632\u064a\u0631\u0629", "\u062c\u0632\u064a\u0631\u0647"
    musa, musi = "\u0645\u0648\u0633\u0649", "\u0645\u0648\u0633\u064a"
    apart = [
        f"{last} {first} {i}"
        for i in range(40)
        for first, last in ((island, musa), (islands, musi))
    ]
    held = {f"A {i} {island} {musi}" for i in range(60)} | {f"{islands} ({musa}) B"}
    with _resolver([{"id": n, "name": n} for n in (*apart, *held)]) as own:
        query = f"{islands} {musi}"
        hits = own.suggest(query, fuzzy="never", top_k=100)
        assert {hit.canonical_name for hit in hits} == held
        first = own.suggest(query, fuzzy="never", top_k=1)
        assert [hit.match_class for hit in first] == [MatchClass.EXACT_PREFIX]


@pytest.mark.parametrize("name", ["USA", "\uff35\uff33\uff21"])
def test_suggest_reads_full_width_letters(name):
    with _resolver([{"id": "a", "name": f"{name} Fund"}]) as own:
        hits = own.suggest("\uff35\uff33\uff21", fuzzy="never")
        assert [hit.highlight_ranges for hit in hits] == [[(0, 3)]]
        # With a wrong letter, no search has a literal match.
        typo = own.suggest("\uff35\uff33\uff21 Fumd")
        assert [hit.match_class for hit in typo] == [MatchClass.FUZZY]


def test_suggest_puts_ended_entities_after_the_others():
    rows = [
        {"id": "a", "name": "North Clinic", "end": "2001-01-01"},
        {"id": "b", "name": "North Clinic Annexe", "end": None},
        {"id": "c", "name": "North Clinic Wards", "end": "2999-01-01"},
        {"id": "d", "name": "Old North Clinic", "end": None},
    ]
    with _resolver(rows, valid_until="end") as own:

        def ids(query):
            return [hit.entity_id for hit in own.suggest(query)]

        assert ids("nor") == ["custom/c", "custom/b", "custom/a", "custom/d"]
        assert ids("Nroth Clinic")[0] == "custom/a"
        # The whole name was typed.
        assert ids("north clinic")[0] == "custom/a"


def test_complete_interior_word_ranks_with_partial_ones():
    rows = [{"id": f"b{i:02}", "name": f"North Yorkshire {i}"} for i in range(60)]
    rows.append({"id": "a", "name": "New York"})
    with _resolver(rows) as resolver:
        hits = resolver.suggest("york", fuzzy="never")
        assert hits[0].canonical_name == "New York"
        assert {hit.match_class for hit in hits} == {MatchClass.TOKEN_PREFIX}


@pytest.mark.parametrize("fuzzy", ["never", "auto"])
@pytest.mark.parametrize(
    ("literal", "query", "other"),
    [
        ("G-7", "G-", "G"),
        ("U.S. Virgin Islands", "U.", "U"),
        ("The G-7", "G-", "The G"),
        ("Team (G-7)", "G-", "The G"),
        ("A*7", "A*", "A"),
    ],
)
def test_suggest_prefers_names_holding_the_typed_punctuation(
    literal, query, other, fuzzy
):
    # More names match without the punctuation than the candidate pool holds.
    rows = [{"id": f"a{i:03}", "name": f"{other} {i}"} for i in range(80)]
    rows.append({"id": "z", "name": literal})
    with _resolver(rows) as resolver:
        hits = resolver.suggest(query, fuzzy=fuzzy)
        assert hits[0].canonical_name == literal
        assert len(hits) == 10


def test_suggest_match_class_outranks_the_typed_punctuation():
    rows = [{"id": "a", "name": "The G-7"}, {"id": "b", "name": "Gabon"}]
    with _resolver(rows) as resolver:
        hits = resolver.suggest("G-", fuzzy="never")
        assert [hit.canonical_name for hit in hits] == ["Gabon", "The G-7"]


@pytest.mark.parametrize(
    ("name", "query", "expected"),
    [
        ("new york", "new", (MatchClass.EXACT_PREFIX, False)),
        ("guinea-bissau", "guinea bissau", (MatchClass.EXACT_PREFIX, True)),
        ("new york", "york", (MatchClass.TOKEN_PREFIX, False)),
        ("north yorkshire", "york", (MatchClass.TOKEN_PREFIX, False)),
        ("new york", "ork", (MatchClass.INFIX, False)),
        ("new york", "paris", None),
        ("new york", "--", None),
    ],
)
def test_name_match_classes(name, query, expected):
    assert name_match(name, match_text(query)) == expected


def _database(path, names, *, script="Latn", legacy=False):
    """Write one entity per item of *names*, optionally with the 2026.10 index."""
    ensure_sqlite_schema(path)
    with closing(sqlite3.connect(path)) as conn:
        if legacy:
            conn.execute("DROP TABLE names_fts")
            conn.execute(
                "CREATE VIRTUAL TABLE names_fts USING fts5("
                "entity_id, value_norm, content='names', content_rowid='rowid')"
            )
        for entity_id, values in names.items():
            conn.execute(
                "INSERT INTO entities VALUES (?, 'custom', ?, ?, NULL, NULL, ?)",
                (entity_id, values[0], values[0].lower(), '{"prominence": 0.5}'),
            )
            conn.executemany(
                "INSERT INTO names VALUES (?, 'canonical', ?, ?, 'en', ?, 0)",
                [(entity_id, value, value.lower(), script) for value in values],
            )
        conn.commit()
    rebuild_fts(path)
    return path


def test_long_script_label_leaves_the_entity_readable(tmp_path):
    path = _database(tmp_path / "x.sqlite", {"a": ["Apple"]}, script="Cyrillic")
    with closing(SQLiteEntityStore(path)) as store:
        for record in (store.get_entity("a"), store.bulk_get_entities(["a"])["a"]):
            assert [(name.value, name.script) for name in record.names] == [
                ("Apple", None)
            ]


@pytest.mark.parametrize("legacy", [False, True])
def test_narrow_read_agrees_with_full_records(tmp_path, monkeypatch, legacy):
    path = _database(
        tmp_path / "x.sqlite",
        {"a": ["Apple Cross", "Pomme"], "b": ["North Apple", "Nord"]},
        legacy=legacy,
    )
    with closing(SQLiteEntityStore(path, shipped=True)) as store:

        def read(reader):
            return {
                entity_id: entity._replace(
                    names=sorted(row for row in entity.names if "app" in row[0])
                )
                for entity_id, entity in reader(["a", "b", "missing"], "app").items()
            }

        full = read(lambda *args: EntityStore._suggest_entities(store, *args))
        assert full["a"].prominence == 0.5
        assert read(store._suggest_entities) == full
        # A query matching much of the index reads names by entity instead.
        monkeypatch.setattr(sqlite_store, "_SUGGEST_MATCH_JOIN_MAX", 1)
        assert read(store._suggest_entities) == full


@pytest.mark.parametrize("legacy", [False, True])
def test_a_well_known_place_is_read_among_many_with_its_first_letters(tmp_path, legacy):
    names = {f"b{i:04}": [f"Long {i}"] for i in range(3000)}
    path = _database(
        tmp_path / "x.sqlite", names | {"z": ["London Town"]}, legacy=legacy
    )
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            """UPDATE entities SET attrs_json = '{"prominence": 0.9}'"""
            " WHERE entity_id = 'z'"
        )
    with closing(SQLiteEntityStore(path, shipped=True)) as store:
        runner = single_pack_runner(store=store, pack_id="custom")
        hits = runner.suggest_prefix(query_norm="lon", top_k=5, fuzzy="never")
        assert hits[0].entity_id == "z"


def test_damaged_overlay_index_keeps_suggestions(tmp_path):
    base = SQLiteEntityStore(_database(tmp_path / "base.sqlite", {"a": ["Apple"]}))
    path = _database(tmp_path / "overlay.sqlite", {"a": ["Apple", "Apple Tree"]})
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("DROP TABLE names_fts_config")
        conn.commit()
    with closing(base), closing(SQLiteEntityStore(path)) as overlay:
        runner = single_pack_runner(
            store=MergingCompositeStore([base, overlay], BaseNormalizer()),
            pack_id="custom",
        )
        token = retrieval_failures.set(NO_FAILURES)
        try:
            hits = runner.suggest_prefix(query_norm="app", top_k=5, fuzzy="never")
            assert [hit.entity_id for hit in hits] == ["a"]
            entity = overlay._suggest_entities(["a"], "app")["a"]
            assert {row[0] for row in entity.names} == {"apple", "apple tree"}
            assert retrieval_failures.get().reasons == (ReasonCode.STORE_ERROR,)
        finally:
            retrieval_failures.reset(token)


def test_damaged_index_is_reported_once(tmp_path):
    path = _database(tmp_path / "data.sqlite", {"a": ["Apple"]})
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("DROP TABLE names_fts_config")
        conn.commit()
    with closing(SQLiteEntityStore(path)) as store:
        runner = single_pack_runner(
            store=store,
            pack_id="custom",
        )
        token = retrieval_failures.set(NO_FAILURES)
        try:
            assert store._suggest_matches("app", None, 50) is None
            runner.suggest_prefix(query_norm="app", top_k=5, fuzzy="never")
            assert retrieval_failures.get().reasons == (ReasonCode.STORE_ERROR,)
        finally:
            retrieval_failures.reset(token)


def test_ranking_does_not_build_full_records(monkeypatch):
    with _resolver(
        [{"id": f"a{i:02}", "name": f"Apple {i}"} for i in range(60)]
    ) as resolver:

        def refuse(*_):
            raise AssertionError("ranking read full records")

        resolver.warm()
        monkeypatch.setattr(SQLiteEntityStore, "bulk_get_entities", refuse)
        assert len(resolver.suggest("app")) == 10


def test_overlay_narrow_read_agrees_with_merged_records():
    with (
        _resolver(
            [{"id": "a", "name": "Bramble"}, {"id": "b", "name": "Briar"}]
        ) as base,
        base.augment(
            [
                {"name": "Bramble", "alias": "Brown Trail"},
                {"name": "Bracken", "alias": "Fern"},
            ],
            link_on=["name"],
            add_aliases=["alias"],
            on_miss="mint",
            cache=False,
        ) as resolver,
    ):
        store = resolver._runner.store_for_domain("custom")
        assert isinstance(store, MergingCompositeStore)
        ids = sorted(store.all_entity_ids())
        assert len(ids) == 3
        narrow = store._suggest_entities(ids, "br")
        full = EntityStore._suggest_entities(store, ids, "br")
        for entity_id in ids:
            assert narrow[entity_id][:3] == full[entity_id][:3]
            names = {row[0] for row in narrow[entity_id].names}
            assert names == {row[0] for row in full[entity_id].names if "br" in row[0]}
        hit = resolver.suggest("brown", fuzzy="never")[0]
        assert (hit.entity_id, hit.canonical_name) == ("custom/a", "Bramble")


@pytest.mark.parametrize("join_max", [2000, 1])
@pytest.mark.parametrize("types", [None, frozenset({"custom.even"})])
@pytest.mark.parametrize("query", ["a", "app", "a-", "tree"])
def test_one_pass_read_agrees_with_separate_reads(monkeypatch, query, types, join_max):
    monkeypatch.setattr(sqlite_store, "_SUGGEST_MATCH_JOIN_MAX", join_max)
    names = ("Apple", "North Apple", "A-7", "The A-7", "A Tree", "Big Apple Tree", "A")
    rows = [
        {"id": f"e{i:02}", "name": f"{names[i % 7]} {'x ' * (i % 4)}".strip()}
        | {"alias": names[i % 5], "kind": f"custom.{'odd' if i % 2 else 'even'}"}
        for i in range(40)
    ]
    with _resolver(rows, entity_type=Column("kind"), aliases=["alias"]) as resolver:
        store = resolver._runner.store_for_domain("custom")
        assert isinstance(store, SQLiteEntityStore)
        for limit in (1, 5, 12, 100):
            hits = [hit[0] for hit in store._search_suggest_prefix(query, types, limit)]
            assert hits
            read = store._suggest_matches(query, types, limit)
            if join_max == 1:
                assert read is None
                continue
            assert read == store._suggest_entities(hits, query)


@pytest.mark.parametrize("fuzzy", ["auto", "always"])
def test_single_pack_skips_fuzzy_when_literals_fill_the_answer(monkeypatch, fuzzy):
    with _resolver(
        [{"id": f"a{i}", "name": f"Apple {i}"} for i in range(3)]
    ) as resolver:
        calls = _count_fuzzy_calls(monkeypatch)
        assert len(resolver.suggest("apple", top_k=3, fuzzy=fuzzy)) == 3
        assert calls == []
        assert len(resolver.suggest("apple", top_k=4, fuzzy=fuzzy)) == 3
        assert len(calls) == 1


@pytest.mark.parametrize("fuzzy", ["auto", "always"])
def test_packs_share_one_decision_about_fuzzy(tmp_path, monkeypatch, fuzzy):
    stores: dict[str, EntityStore] = {
        pack_id: SQLiteEntityStore(_database(tmp_path / f"{pack_id}.sqlite", names))
        for pack_id, names in {
            # Entity "both" is in each pack, so three entities match "apple".
            "geo": {"a": ["Apple"], "both": ["Apple Cross"]},
            "org": {"b": ["Apple Tree"], "both": ["Apple Cross"], "c": ["Aple"]},
        }.items()
    }
    multi = MultiPackRunner(
        packs={"geo": GeoPack(), "org": OrgPack()},
        stores=stores,
    )
    try:
        calls = _count_fuzzy_calls(monkeypatch)
        hits = multi.suggest_prefix(query_norm="apple", top_k=3, fuzzy=fuzzy)
        assert {(hit.entity_id, hit.pack_id) for hit in hits} == {
            ("a", "geo"),
            ("both", "geo"),
            ("b", "org"),
        }
        assert calls == []

        hits = multi.suggest_prefix(query_norm="apple", top_k=4, fuzzy=fuzzy)
        assert len(calls) == 2
        assert [hit.entity_id for hit in hits][-1] == "c"
        assert [hit.match_class for hit in hits].count(MatchClass.FUZZY) == 1
    finally:
        multi.close()
        for store in stores.values():
            store.close()
