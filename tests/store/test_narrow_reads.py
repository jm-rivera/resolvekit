"""Reads of single fields and of many relations agree with the full reads."""

import sqlite3
from collections.abc import Callable, Iterator
from datetime import date
from functools import partial
from pathlib import Path
from random import Random

import pytest

from resolvekit import Resolver
from resolvekit._core.linking import BaseNormalizer
from resolvekit._core.store.interface import EntityStore
from resolvekit._core.store.merging import MergingCompositeStore, OverlayPolicy
from resolvekit._core.store.sqlite import SQLiteEntityStore
from resolvekit._shared.build import BaseDataPackBuilder

# More than one chunk of any read.
_COUNT = 2000


def _write_pack(path: Path, *, seed: int, first: int, count: int) -> Path:
    """Write random entities and links. Some links target IDs of no pack."""
    random = Random(seed)
    with BaseDataPackBuilder(output_dir=path) as builder:
        db_path = builder.create_database()
        for number in range(first, first + count):
            entity_id = f"e/{number}"
            kind = random.choice(["geo.country", "geo.admin1"])
            builder.add_entity(entity_id, kind, f"Name {number} {seed}", f"n{number}")
            if random.random() < 0.6:
                builder.add_code(entity_id, "iso3", f"C{seed}{number}", f"c{number}")
            if random.random() < 0.3:
                builder.add_code(entity_id, "iso_numeric", str(number), str(number))
            for target in random.sample(range(_COUNT + 300), 3):
                builder.add_relation(
                    entity_id,
                    "contained_in",
                    f"e/{target}",
                    valid_until=random.choice([None, "2020-01-01"]),
                )
        builder.finalize()
    return db_path


@pytest.fixture(scope="module")
def pack_paths(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("narrow")
    # The second pack shares some entities with the first and adds others.
    return (
        _write_pack(root / "base", seed=1, first=0, count=_COUNT),
        _write_pack(root / "overlay", seed=2, first=_COUNT - 200, count=400),
    )


def _merged(policy: OverlayPolicy) -> Callable[[list[EntityStore]], EntityStore]:
    return lambda stores: MergingCompositeStore(
        stores, BaseNormalizer(), [None, policy]
    )


@pytest.fixture(
    params=[
        lambda stores: stores[0],
        _merged(OverlayPolicy()),
        _merged(OverlayPolicy(allow_new_entities=True)),
        _merged(OverlayPolicy(preserve_canonical_name=True)),
    ],
    ids=["sqlite", "restricted", "open", "keeps_names"],
)
def store(
    request: pytest.FixtureRequest, pack_paths: tuple[Path, Path]
) -> Iterator[EntityStore]:
    stores = [SQLiteEntityStore(path) for path in pack_paths]
    yield request.param(stores)
    for part in stores:
        part.close()


def test_single_fields_match_the_records(store: EntityStore) -> None:
    ids = {f"e/{number}" for number in range(_COUNT + 300)}
    records = store.bulk_get_entities(sorted(ids))
    assert store.entity_types_by_id(ids) == {
        eid: record.entity_type for eid, record in records.items()
    }
    assert store.canonical_names_by_id(ids) == {
        eid: record.canonical_name for eid, record in records.items()
    }
    for system in ("iso3", "iso_numeric"):
        codes = store.codes_by_id(ids, system)
        assert codes, system
        assert codes == {
            eid: code
            for eid, record in records.items()
            if (code := record.code(system)) is not None
        }


def test_many_targets_match_one_at_a_time(store: EntityStore) -> None:
    targets = [f"e/{number}" for number in range(_COUNT + 300)]
    for as_of in (None, date(2019, 1, 1), date(2026, 1, 1)):
        found = store.bulk_get_reverse_relations(targets, "contained_in", as_of=as_of)
        one_by_one = {
            target: sources
            for target in targets
            if (
                sources := store.get_reverse_relations(
                    target, "contained_in", as_of=as_of
                )
            )
        }
        assert found == one_by_one
        assert found


def test_many_targets_take_few_queries(
    pack_paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    statements: list[str] = []
    connect = sqlite3.connect

    def traced(*args, **kwargs) -> sqlite3.Connection:
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(sqlite3, "connect", traced)
    store = SQLiteEntityStore(pack_paths[0])
    try:
        statements.clear()
        targets = [f"e/{number}" for number in range(_COUNT)]
        assert store.bulk_get_reverse_relations(targets, "contained_in")
        assert 0 < len(statements) <= _COUNT // 100
    finally:
        store.close()


def test_suggest_reads_many_names_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """``sqlite3`` gives other threads the interpreter lock at each row."""
    rows: list[object] = []

    class Cursor(sqlite3.Cursor):
        def __next__(self) -> object:
            row = super().__next__()
            rows.append(row)
            return row

        def fetchone(self) -> object:
            row = super().fetchone()
            rows.append(row)
            return row

        def fetchall(self) -> list[object]:
            found = super().fetchall()
            rows.extend(found)
            return found

    class Connection(sqlite3.Connection):
        def execute(self, *args) -> sqlite3.Cursor:
            return self.cursor(Cursor).execute(*args)

    monkeypatch.setattr(
        sqlite3, "connect", partial(sqlite3.connect, factory=Connection)
    )
    records = [{"id": f"a/{n}", "name": f"Harbour {n}"} for n in range(1000)]
    with Resolver.from_records(records, id="id", name="name", cache=False) as resolver:
        resolver.suggest("harb")
        rows.clear()
        assert len(resolver.suggest("harbo")) == 10
        assert 0 < len(rows) < 100


def test_reads_of_ids_leave_nothing_out(store: EntityStore) -> None:
    """They can give more, because layers hide some rows of one another."""
    ids = {f"e/{number}" for number in range(_COUNT + 300)}
    types = store.entity_types_by_id(ids)
    for entity_type in set(types.values()):
        listed = store.entity_ids_by_type(entity_type)
        held = {eid for eid, kind in types.items() if kind == entity_type}
        assert listed is None or held <= listed
    targets = store.relation_targets(ids, "contained_in")
    linked = {one for eid in ids for one in store.get_relations(eid, "contained_in")}
    assert linked
    assert targets is None or linked <= targets
