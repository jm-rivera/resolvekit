"""A record read from a store behaves like one that pydantic built from its values."""

import copy
import pickle
import sqlite3
import sys
import tracemalloc
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from pathlib import Path
from threading import Barrier

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from resolvekit._core.model import (
    CodeRecord,
    EntityRecord,
    NameRecord,
    RelationRecord,
    entity,
)
from resolvekit._core.sqlite_snapshot import SQLiteSnapshot
from resolvekit._core.store.sqlite import SQLiteEntityStore
from resolvekit._shared.build.schema import SCHEMA_SQL

_EXPECTED = EntityRecord(
    entity_id="place/a",
    entity_type="geo.city",
    canonical_name="Alpha",
    canonical_name_norm="alpha",
    names=[
        NameRecord(
            value="alfa",
            value_norm="alfa",
            kind="alias",
            lang="zh-Hant",
            script="Latn",
            is_preferred=False,
        ),
        NameRecord(
            value="Alpha",
            value_norm="alpha",
            kind="canonical",
            lang="en",
            script="",
            is_preferred=True,
        ),
    ],
    codes=[CodeRecord(system="iso_numeric", value="4", value_norm="4")],
    relations=[
        RelationRecord(
            relation_type="contained_in",
            target_id="place/b",
            valid_from="2001-01-01",
            valid_until=None,
        )
    ],
    valid_from=None,
    valid_until=None,
    attributes={"level": 2, "area": 1.5, "capital": True, "motto": "caf\u00e9"},
    prominence=1.0,
    country_code="FR",
)


def _write(conn: sqlite3.Connection, entity_id: str) -> None:
    conn.execute(
        "INSERT INTO entities VALUES (?, 'geo.city', 'Alpha', 'alpha', NULL, NULL, ?)",
        (
            entity_id,
            '{"level": 2, "area": 1.5, "capital": true, "motto": "caf\\u00e9",'
            ' "prominence": 1, "country_code": "FR", "source": "x", "snapshot": true,'
            ' "source_reference": "x", "raw_entity_type": "x",'
            ' "source_class_family": "x"}',
        ),
    )
    conn.executemany(
        "INSERT INTO names VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (entity_id, "canonical", "Alpha", "alpha", "en", "", 1),
            (entity_id, "alias", "alfa", "alfa", "zh-Hant", "Latn", 0),
        ],
    )
    conn.execute("INSERT INTO codes VALUES (?, 'iso_numeric', '4', '4')", (entity_id,))
    conn.execute(
        "INSERT INTO relations VALUES"
        " (?, 'contained_in', 'place/b', '2001-01-01', NULL)",
        (entity_id,),
    )


def _open(path: Path) -> SQLiteEntityStore:
    return SQLiteEntityStore(path, shipped=True, snapshot=SQLiteSnapshot.capture(path))


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "entities.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(SCHEMA_SQL)
        _write(conn, "place/a")
        conn.commit()
    return path


@pytest.fixture(params=["cached", "uncached", "detached"])
def read(database: Path, request: pytest.FixtureRequest) -> Iterator[Callable]:
    """Return a function that gives a new record, none of whose parts is in use."""
    with closing(_open(database)) as store:
        yield {
            "cached": lambda: store.get_entity("place/a"),
            "uncached": lambda: store._read_entities(["place/a"])["place/a"],
            "detached": lambda: store.get_entity("place/a")._detached(),
        }[request.param]


def _outcome(use: Callable[[EntityRecord], object], record: EntityRecord) -> object:
    try:
        return use(record)
    except Exception as error:
        return type(error), str(error)


@pytest.mark.parametrize(
    "use",
    [
        lambda record: record == _EXPECTED,
        _EXPECTED.__eq__,
        repr,
        str,
        list,
        vars,
        dir,
        hash,
        copy.copy,
        copy.deepcopy,
        lambda record: pickle.loads(pickle.dumps(record)),
        lambda record: record.model_copy(update={"codes": []}),
        lambda record: list(record.model_dump()),
        lambda record: record.model_dump(exclude_unset=True, exclude_defaults=True),
        lambda record: record.model_dump_json(),
        lambda record: TypeAdapter(list[EntityRecord]).dump_json([record]),
        lambda record: TypeAdapter(object).dump_python(record),
        lambda record: record.model_fields_set,
        lambda record: [name.model_fields_set for name in record.names],
        lambda record: record.valid_until,
        lambda record: record.codes_dict,
        lambda record: record.missing,
        lambda record: setattr(record, "names", []),
        lambda record: delattr(record, "names"),
        lambda record: setattr(record.names[0], "value", "x"),
    ],
)
def test_first_use_of_a_stored_record(
    read: Callable[[], EntityRecord], use: Callable[[EntityRecord], object]
) -> None:
    record = read()
    expected = _outcome(use, _EXPECTED)
    if use is dir:
        # Private names depend on the way a record was made.
        assert {n for n in dir(record) if n[0] != "_"} == {
            n for n in expected if n[0] != "_"
        }
        return
    assert _outcome(use, record) == expected
    assert record == _EXPECTED


def test_records_are_whole_if_pydantic_would_miss_their_parts(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(entity, "_pydantic_reads_parts", lambda: False)
    read_values = BaseModel.__dict__["__dict__"].__get__
    with closing(_open(database)) as store:
        for record in (
            store.get_entity("place/a"),
            store._read_entities(["place/a"])["place/a"],
        ):
            assert read_values(record) == vars(_EXPECTED)


def test_records_outlive_their_store(database: Path) -> None:
    with closing(_open(database)) as store:
        records = [
            store.get_entity("place/a"),
            store._read_entities(["place/a"])["place/a"],
        ]
    assert records == [_EXPECTED, _EXPECTED]


def test_printing_an_unread_record_counts_its_parts(
    read: Callable[[], EntityRecord],
) -> None:
    assert "names=2, codes=1, relations=1" in str(read())


def test_callers_own_what_they_change(read: Callable[[], EntityRecord]) -> None:
    changed = read()
    changed.names.clear()
    copied = changed._detached()
    changed.names.extend(_EXPECTED.names)
    changed.codes.clear()
    changed.attributes["level"] = 3
    changed.model_fields_set.clear()

    assert read() == _EXPECTED
    assert read().model_fields_set == set(EntityRecord.model_fields)
    assert (copied.names, copied.codes) == ([], _EXPECTED.codes)
    assert copied.attributes == _EXPECTED.attributes


def test_parts_of_two_reads_have_their_own_field_names(database: Path) -> None:
    with closing(_open(database)) as store:
        one, other = (store._read_entities(["place/a"])["place/a"] for _ in range(2))
    one.codes[0].model_fields_set.clear()
    assert one.codes[0].model_fields_set == set()
    assert other.codes[0].model_fields_set == set(CodeRecord.model_fields)


def test_threads_share_the_parts_of_a_record(
    read: Callable[[], EntityRecord], request: pytest.FixtureRequest
) -> None:
    request.addfinalizer(partial(sys.setswitchinterval, sys.getswitchinterval()))
    sys.setswitchinterval(1e-6)
    ready = Barrier(8)

    def parts(record: EntityRecord) -> tuple[object, ...]:
        ready.wait()
        names = record.names
        return names, record.__dict__["names"], record.codes, record.attributes

    with ThreadPoolExecutor(8) as pool:
        for _ in range(50):
            record = read()
            seen = list(pool.map(parts, [record] * 8))
            assert len({id(names) for names, *_ in seen}) == 1
            assert all(names is again for names, again, *_ in seen)
            assert len({id(codes) for _, _, codes, _ in seen}) == 1


_INVALID = [
    ("entities", "entity_type", ""),
    ("entities", "canonical_name", b"\xff"),
    ("entities", "canonical_name_norm", ""),
    ("entities", "valid_from", "2020-13-01"),
    ("entities", "valid_until", "soon"),
    ("entities", "attrs_json", '{"a": null}'),
    ("entities", "attrs_json", '{"a": [1]}'),
    ("entities", "attrs_json", "[1]"),
    ("names", "value", ""),
    ("names", "value", b"\xff"),
    ("names", "value_norm", ""),
    ("names", "name_kind", ""),
    ("names", "lang", "english"),
    ("names", "lang", "en-" + "a" * 70),
    ("codes", "system", ""),
    ("codes", "value", ""),
    ("codes", "value_norm", ""),
    ("relations", "relation_type", ""),
    ("relations", "target_id", ""),
    ("relations", "valid_from", b"\xff"),
    ("relations", "valid_until", b"\xff"),
]


@pytest.mark.parametrize(("table", "column", "value"), _INVALID)
def test_invalid_rows_are_refused_when_read(
    database: Path, table: str, column: str, value: object
) -> None:
    with closing(sqlite3.connect(database)) as conn:
        conn.execute(f"UPDATE {table} SET {column} = ?", (value,))
        conn.commit()
    with closing(_open(database)) as store:
        for read in (store.get_entity, lambda eid: store.bulk_get_entities([eid])):
            with pytest.raises(ValidationError):
                read("place/a")


def test_unused_parts_take_little_memory(database: Path) -> None:
    ids = [f"place/{number:04}" for number in range(2000)]
    with closing(sqlite3.connect(database)) as conn:
        for entity_id in ids:
            _write(conn, entity_id)
        conn.commit()
    with closing(_open(database)) as store:
        store.bulk_get_entities(ids)
        tracemalloc.start()
        try:
            records = store.bulk_get_entities(ids)
            unused, _ = tracemalloc.get_traced_memory()
            for record in records.values():
                record.model_dump()
            used, _ = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert unused / len(ids) < 1200
    # Built one by one by pydantic, the parts take 5,900 bytes.
    assert used / len(ids) < 4000
