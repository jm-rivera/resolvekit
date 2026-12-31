"""SQLite stores built before ``os.fork()`` keep working in the child."""

import faulthandler
import gc
import multiprocessing
import os
import sqlite3
import sys
import tempfile
import threading
import warnings
from contextlib import closing

import pytest

from resolvekit._core.sqlite_snapshot import SQLiteSnapshot
from resolvekit._core.store._sqlite_pool import SQLitePool
from resolvekit._core.store.composed_sqlite import (
    TemporarySQLiteEntityStore,
    _StageLock,
)
from resolvekit._core.store.memory_database import MemoryDatabase
from resolvekit._core.store.sqlite import SQLiteEntityStore

# Registers the shared ``test_db`` fixture in this module.
from tests.core.test_sqlite_store import test_db  # noqa: F401

pytestmark = pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(),
    reason="needs the fork start method",
)

# Generous, since a deadlocked child would otherwise hang the suite.
CHILD_TIMEOUT = 30


# How often this process closed or freed a connection of another process.
_foreign_closes: list[int] = []


class _TrackedConnection(sqlite3.Connection):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._opened_by = os.getpid()

    def _record(self) -> None:
        if self._opened_by != os.getpid():
            _foreign_closes.append(self._opened_by)

    def close(self) -> None:
        self._record()
        super().close()

    def __del__(self) -> None:
        self._record()


@pytest.fixture(autouse=True)
def track_connections(monkeypatch):
    connect = sqlite3.connect

    def tracked(*args, **kwargs):
        return connect(*args, factory=_TrackedConnection, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", tracked)


def _lookups(store) -> tuple[set[str], list[str], str | None]:
    entity = store.get_entity("country/USA")
    return (
        store.all_entity_ids(),
        store.lookup_code("iso3", "usa"),
        None if entity is None else entity.canonical_name,
    )


def _run_in_child(lookup, close=lambda: None) -> tuple[int | None, object]:
    """Fork, run *lookup* and *close* in the child, and return the result.

    The exit code is the number of the parent's connections that the child closed. A
    child that hangs prints the stack of each of its threads and exits. The test
    then fails with the exit code and the stacks.
    """
    ctx = multiprocessing.get_context("fork")
    results = ctx.SimpleQueue()

    with tempfile.TemporaryFile("w+") as stacks:

        def child() -> None:
            faulthandler.dump_traceback_later(CHILD_TIMEOUT, exit=True, file=stacks)
            try:
                results.put(lookup())
            except BaseException as exc:
                results.put(repr(exc))
            finally:
                close()
            # An unreachable connection counts too, even one in a reference cycle.
            gc.collect()
            sys.exit(len(_foreign_closes))

        process = ctx.Process(target=child)
        with warnings.catch_warnings():
            # Python 3.12 warns when a process with threads forks.
            warnings.simplefilter("ignore", DeprecationWarning)
            process.start()
        process.join(2 * CHILD_TIMEOUT)
        if process.is_alive():
            process.kill()
            process.join()
        stacks.seek(0)
        if (hung := stacks.read()) or process.exitcode < 0:
            pytest.fail(f"child exited with code {process.exitcode}\n{hung}")
    return process.exitcode, results.get() if not results.empty() else None


def test_store_in_memory_works_in_child_and_parent(
    test_db,  # noqa: F811 (the fixture imported above)
):
    snapshot = MemoryDatabase.copy_of(SQLiteSnapshot.capture(test_db))
    test_db.unlink()
    with closing(SQLiteEntityStore(test_db, snapshot=snapshot)) as store:
        expected = _lookups(store)
        assert expected[1]
        assert _run_in_child(lambda: _lookups(store), store.close) == (0, expected)
        assert _lookups(store) == expected


@pytest.fixture
def temporary_store(request):
    database = request.getfixturevalue("test_db")
    directory = database.parent / "temporary"
    directory.mkdir()
    database = database.rename(directory / "entities.sqlite")
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("ALTER TABLE entities ADD COLUMN prominence REAL")
        conn.execute("ALTER TABLE entities ADD COLUMN country_code TEXT")
    store = TemporarySQLiteEntityStore(
        database, temp_dir=directory, lock=_StageLock(directory)
    )
    yield store, directory
    store.close()


def test_store_built_before_fork_works_in_child_and_parent(temporary_store):
    store, directory = temporary_store
    expected = _lookups(store)

    exitcode, result = _run_in_child(lambda: _lookups(store), store.close)

    assert exitcode == 0
    assert result == expected
    # Closing the store in the child leaves the parent's files and pool alone.
    assert directory.exists()
    assert _lookups(store) == expected


def test_child_does_not_deadlock_on_lock_held_at_fork(temporary_store):
    store, _ = temporary_store
    expected = _lookups(store)
    holding = threading.Event()
    done = threading.Event()

    def hold_pool_lock() -> None:
        with store._pool._available:
            holding.set()
            done.wait(CHILD_TIMEOUT)

    holder = threading.Thread(target=hold_pool_lock)
    holder.start()
    try:
        holding.wait(CHILD_TIMEOUT)
        exitcode, result = _run_in_child(lambda: _lookups(store), store.close)
    finally:
        done.set()
        holder.join()

    assert exitcode == 0
    assert result == expected
    assert _lookups(store) == expected


def test_child_does_not_deadlock_when_the_reset_collects_a_store(
    test_db,  # noqa: F811 (the fixture imported above)
    monkeypatch,
):
    store = SQLiteEntityStore(test_db)
    new_lock = SQLitePool._new_lock

    def new_lock_and_collect(pool):
        new_lock(pool)
        gc.collect()  # Any allocation during the reset can do this.

    gc.disable()
    try:
        unreachable = SQLiteEntityStore(test_db)
        unreachable.itself = unreachable
        del unreachable
        monkeypatch.setattr(SQLitePool, "_new_lock", new_lock_and_collect)
        exitcode, result = _run_in_child(store.all_entity_ids, store.close)
    finally:
        gc.enable()
    store.close()

    assert exitcode == 0
    assert result
