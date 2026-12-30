"""Cached store reads return exactly what the database returns."""

import json
import random
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

import resolvekit
from resolvekit._core._retrieval_health import NO_FAILURES, retrieval_failures
from resolvekit._core.model import (
    CodeRecord,
    EntityRecord,
    NameRecord,
    RelationRecord,
)
from resolvekit._core.sqlite_snapshot import SQLiteSnapshot
from resolvekit._core.store import sqlite as sqlite_store
from resolvekit._core.store.sqlite import SQLiteEntityStore
from resolvekit._shared.build.schema import SCHEMA_SQL

_BUNDLED = sorted(
    (Path(resolvekit.__file__).parent / "_data").glob("*/*/entities.sqlite")
)


def _open(path: Path) -> SQLiteEntityStore:
    return SQLiteEntityStore(path, snapshot=SQLiteSnapshot.capture(path))


def _count_statements(store: SQLiteEntityStore) -> list[str]:
    statements: list[str] = []
    for conn in store._pool._live:
        conn.set_trace_callback(statements.append)
    return statements


def _bundled_id(path: Path) -> str:
    return "/".join(path.parts[-3:-1])


@pytest.fixture(params=_BUNDLED, ids=_bundled_id)
def bundled(request: pytest.FixtureRequest) -> Iterator[SQLiteEntityStore]:
    with closing(_open(request.param)) as store:
        yield store


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "entities.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(SCHEMA_SQL)
        # Written out of ID order, so an order taken from storage is visible.
        for entity_id in ("c", "a", "b"):
            conn.execute(
                "INSERT INTO entities VALUES (?, 'geo.country', ?, ?, NULL, NULL, ?)",
                (entity_id, entity_id.upper(), entity_id, '{"k": 1}'),
            )
            conn.executemany(
                "INSERT INTO names (entity_id, name_kind, value, value_norm)"
                " VALUES (?, ?, 'Shared', 'shared')",
                [(entity_id, "alias"), (entity_id, "canonical")],
            )
            conn.execute(
                "INSERT INTO codes VALUES (?, 'iso2', 'XX', 'xx')", (entity_id,)
            )
        conn.executemany(
            "INSERT INTO relations (entity_id, relation_type, target_id)"
            " VALUES ('a', ?, ?)",
            [("contained_in", "c"), ("contained_in", "b"), ("member_of", "d")],
        )
        conn.commit()
    return path


@pytest.fixture
def snapshot_store(database: Path) -> Iterator[SQLiteEntityStore]:
    with closing(_open(database)) as store:
        yield store


def test_bundled_databases_are_found() -> None:
    assert _BUNDLED


def test_records_hold_what_the_tables_hold(bundled: SQLiteEntityStore) -> None:
    ids = sorted(bundled.all_entity_ids())
    records = bundled._read_entities(ids)
    with bundled._connection() as conn:

        def rows(columns: str, table: str, entity_id: str) -> list[dict[str, object]]:
            found = conn.execute(
                f"SELECT {columns} FROM {table} WHERE entity_id = ?", (entity_id,)
            )
            return [dict(row) for row in found]

        for entity_id in random.Random(7).sample(ids, min(len(ids), 200)):
            [entity] = rows("*", "entities", entity_id)
            attributes = entity.pop("attrs_json")
            expected = EntityRecord(
                **entity,
                attributes=json.loads(attributes) if attributes else {},
                names=[
                    NameRecord(**row)
                    for row in rows(
                        "value, value_norm, name_kind AS kind, lang, script,"
                        " is_preferred",
                        "names",
                        entity_id,
                    )
                ],
                codes=[
                    CodeRecord(**row)
                    for row in rows("system, value, value_norm", "codes", entity_id)
                ],
                relations=[
                    RelationRecord(**row)
                    for row in rows(
                        "relation_type, target_id, valid_from, valid_until",
                        "relations",
                        entity_id,
                    )
                ],
            )
            assert records[entity_id] == expected
            assert bundled._read_entities([entity_id]) == {entity_id: expected}


def test_bulk_reads_keep_database_order(bundled: SQLiteEntityStore) -> None:
    rng = random.Random(7)
    ids = sorted(bundled.all_entity_ids())
    # Few enough distinct IDs that calls mix hits, misses, and repeats.
    pool = [*rng.sample(ids, min(len(ids), 150)), "missing/a", "missing/b"]
    assert bundled._bulk_reads_in_id_order
    for _ in range(80):
        asked = rng.choices(pool, k=rng.randint(1, sqlite_store._BULK_CACHED_MAX + 4))
        expected = bundled._read_entities(asked)
        assert list(bundled.bulk_get_entities(asked).items()) == list(expected.items())


def test_name_lookups_match_the_original_query(bundled: SQLiteEntityStore) -> None:
    rng = random.Random(7)
    with bundled._connection() as conn:
        rows = conn.execute("SELECT DISTINCT value_norm FROM names").fetchall()
        kinds = [row[0] for row in conn.execute("SELECT DISTINCT name_kind FROM names")]
        shared = conn.execute(
            "SELECT value_norm FROM names GROUP BY value_norm"
            " HAVING COUNT(DISTINCT entity_id) > 1 OR COUNT(DISTINCT name_kind) > 1"
        ).fetchall()
    values = sorted(row[0] for row in rows)
    values = rng.sample(values, min(len(values), 300)) + [row[0] for row in shared]
    choices = [None, set(), *({kind} for kind in kinds), set(kinds[:2]), {"absent"}]
    for value in [*values, "no such name", "\N{LATIN SMALL LETTER E WITH ACUTE}"]:
        for name_kinds in choices:
            clause = ""
            if name_kinds:
                clause = f" AND name_kind IN ({','.join('?' * len(name_kinds))})"
            with bundled._connection() as conn:
                expected = conn.execute(
                    "SELECT DISTINCT entity_id FROM names WHERE value_norm = ?"
                    f"{clause} ORDER BY entity_id",
                    (value, *(name_kinds or ())),
                ).fetchall()
            assert bundled.lookup_name_exact(value, name_kinds) == [
                row[0] for row in expected
            ]


def test_code_lookups_match_the_original_query(bundled: SQLiteEntityStore) -> None:
    with bundled._connection() as conn:
        rows = conn.execute(
            "SELECT system, value_norm, entity_id FROM codes"
            " ORDER BY value_norm, entity_id, system"
        ).fetchall()
    by_value: dict[str, list[tuple[str, str]]] = {}
    for system, value, entity_id in rows:
        by_value.setdefault(value, []).append((entity_id, system))
    for value, owners in random.Random(7).sample(
        sorted(by_value.items()), min(len(by_value), 500)
    ):
        for _ in range(2):
            assert bundled.lookup_code_any(value) == owners
            for system in {system for _, system in owners}:
                assert bundled.lookup_code(system, value) == [
                    entity_id for entity_id, owner in owners if owner == system
                ]


def test_only_missing_entities_are_queried(snapshot_store: SQLiteEntityStore) -> None:
    snapshot_store.get_entity("a")
    statements = _count_statements(snapshot_store)
    assert list(snapshot_store.bulk_get_entities(["c", "a", "gone"])) == ["a", "c"]
    assert len(statements) == 4
    assert not any("'a'" in statement for statement in statements)

    statements.clear()
    assert list(snapshot_store.bulk_get_entities(["gone", "c", "a"])) == ["a", "c"]
    assert snapshot_store.get_entity("c") is not None
    assert snapshot_store.get_entity("gone") is None
    assert statements == []


def test_repeated_lookups_run_one_statement(snapshot_store: SQLiteEntityStore) -> None:
    statements = _count_statements(snapshot_store)
    for name_kinds in (None, {"alias"}, {"canonical", "alias"}):
        assert snapshot_store.lookup_name_exact("shared", name_kinds) == ["a", "b", "c"]
    assert len(statements) == 1

    statements.clear()
    for _ in range(2):
        assert snapshot_store.get_relations("a", "contained_in") == ["b", "c"]
        assert snapshot_store.get_relations("a", "member_of") == ["d"]
        assert snapshot_store.get_relations("a") == ["b", "c", "d"]
        assert snapshot_store.get_relations("b") == []
    assert len(statements) == 4


def test_callers_own_the_results(snapshot_store: SQLiteEntityStore) -> None:
    for _ in range(2):
        record = snapshot_store.bulk_get_entities(["a"])["a"]
        assert len(record.names) == 2
        assert record.attributes == {"k": 1}
        record.names.clear()
        record.attributes.clear()

        names = snapshot_store.lookup_name_exact("shared")
        codes = snapshot_store.lookup_code("iso2", "xx")
        pairs = snapshot_store.lookup_code_any("xx")
        assert (
            names == codes == [entity_id for entity_id, _ in pairs] == ["a", "b", "c"]
        )
        links = snapshot_store.get_relations("a")
        assert links == ["b", "c", "d"]
        links.clear()
        names.clear()
        codes.clear()
        pairs.clear()


def test_closed_store_does_not_answer_from_its_caches(database: Path) -> None:
    store = _open(database)
    reads = (
        lambda: store.bulk_get_entities(["a"]),
        lambda: store.get_entity("a"),
        lambda: store.lookup_name_exact("shared"),
        lambda: store.lookup_code("iso2", "xx"),
        lambda: store.lookup_code_any("xx"),
        lambda: store.get_relations("a"),
        lambda: store._suggest_entities(["a"]),
    )
    for read in reads:
        assert read()
    store.close()
    for read in reads:
        with pytest.raises(RuntimeError, match="closed"):
            read()


def test_long_values_are_not_retained(snapshot_store: SQLiteEntityStore) -> None:
    value = "x" * (sqlite_store._CACHED_VALUE_MAX_LENGTH + 1)
    assert snapshot_store.lookup_name_exact(value) == []
    assert snapshot_store._cached_name_owners.cache_info().currsize == 0


def test_unindexed_entities_keep_storage_order(database: Path) -> None:
    with closing(sqlite3.connect(database)) as conn:
        conn.executescript(
            "CREATE TABLE plain AS SELECT * FROM entities;"
            "DROP TABLE entities; ALTER TABLE plain RENAME TO entities;"
        )
    with closing(_open(database)) as store:
        for _ in range(2):
            assert list(store.bulk_get_entities(["a", "b", "c"])) == ["c", "a", "b"]


def test_writable_store_sees_new_rows(database: Path) -> None:
    with closing(SQLiteEntityStore(database)) as store:
        assert store.lookup_name_exact("new") == []
        assert store.search_fulltext("new") == []
        assert store.lookup_code("iso2", "nw") == store.lookup_code_any("nw") == []
        assert store.get_relations("b") == []
        assert store.bulk_get_entities(["a"])["a"].canonical_name == "A"
        with store._connection() as conn:
            conn.execute(
                "INSERT INTO names (entity_id, name_kind, value, value_norm)"
                " VALUES ('a', 'alias', 'New', 'new')"
            )
            conn.execute("INSERT INTO names_fts(names_fts) VALUES ('rebuild')")
            conn.execute(
                "INSERT INTO relations (entity_id, relation_type, target_id)"
                " VALUES ('b', 'contained_in', 'c')"
            )
            conn.execute("UPDATE codes SET value_norm = 'nw' WHERE entity_id = 'a'")
            conn.execute(
                "UPDATE entities SET canonical_name = 'New' WHERE entity_id = 'a'"
            )
            conn.commit()
        assert store.lookup_name_exact("new") == ["a"]
        assert [hit[0] for hit in store.search_fulltext("new")] == ["a"]
        assert store.lookup_code("iso2", "nw") == ["a"]
        assert store.lookup_code_any("nw") == [("a", "iso2")]
        assert store.get_relations("b") == ["c"]
        assert store.bulk_get_entities(["a"])["a"].canonical_name == "New"


def test_suggest_entities_match_an_uncached_read(bundled: SQLiteEntityStore) -> None:
    ids = sorted(bundled.all_entity_ids())
    asked = [*random.Random(7).sample(ids, min(len(ids), 600)), "missing/a"]
    details = bundled._read_suggest_details(asked)
    assert "missing/a" not in details
    for _ in range(2):
        found = bundled._suggest_entities(asked)
        read = {eid: (*e[:3], e.valid_until) for eid, e in found.items()}
        assert read == details
        for entity in found.values():
            assert entity.names == []
            # The caller fills this list, so it must not come from the cache.
            entity.names.append(("x", "x", "alias", "x"))


def _search_texts(store: SQLiteEntityStore) -> list[str]:
    rng = random.Random(7)
    with store._connection() as conn:
        names = [row[0] for row in conn.execute("SELECT value_norm FROM names")]
    texts = ["", " ", "&", "a & b", '"', 'say "cheese"', "-", "\N{SNOWMAN}", "zzqx"]
    for name in rng.sample(names, min(len(names), 400)):
        words = name.split()
        other = rng.choice(names).split()
        texts += [
            name,
            name[: rng.randint(1, len(name))],
            " ".join(rng.sample(words, len(words))),
            " ".join([words[0], other[-1]]),
            " & ".join(words),
            f"{name} zzqx",
            f"zzqx {name}",
            f"zzqx & {words[-1]}",
            f"({name}) -",
            f"{name[: rng.randint(1, len(name))]} ...",
        ]
    return texts


def test_fulltext_check_never_hides_a_match(
    bundled: SQLiteEntityStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    texts = _search_texts(bundled)
    scope = set(sorted(bundled.all_entity_ids())[::5])

    def search(text: str) -> tuple[object, ...]:
        return (
            bundled.search_fulltext(text, limit=20),
            bundled.search_fulltext(text, limit=20, skip_phrase=True),
            bundled.search_prefix(text, "name", 20),
            bundled._search_fulltext_in_scope(
                text, 20, lambda ids: [eid for eid in ids if eid in scope]
            ),
        )

    checked = [search(text) for text in texts]
    monkeypatch.setattr(bundled, "_fulltext_may_match", lambda *_, **__: True)
    for text, found in zip(texts, checked, strict=True):
        assert found == search(text), text


def test_a_nul_character_separates_words(bundled: SQLiteEntityStore) -> None:
    text = next(
        name for name, *_ in bundled.iter_suggest_names() if len(name.split()) == 2
    )
    token = retrieval_failures.set(NO_FAILURES)
    try:
        found = bundled.search_fulltext(text)
        assert found
        assert bundled.search_fulltext(text.replace(" ", "\0")) == found
        assert bundled.search_fulltext("zzqx a\0b") == []
        assert retrieval_failures.get() == NO_FAILURES
    finally:
        retrieval_failures.reset(token)


def test_a_connection_returns_to_the_pool_after_an_error(
    snapshot_store: SQLiteEntityStore,
) -> None:
    pool = snapshot_store._pool
    idle = len(pool._idle)
    with pytest.raises(ZeroDivisionError), snapshot_store._connection():
        assert len(pool._idle) == idle - 1
        raise ZeroDivisionError
    assert len(pool._idle) == idle
