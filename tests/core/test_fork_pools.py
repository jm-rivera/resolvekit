"""SQLite stores built before ``os.fork()`` keep working in the child."""

import multiprocessing
import threading
import warnings

import pytest

from resolvekit.core.store.composed_sqlite import TemporarySQLiteEntityStore

# Registers the shared ``test_db`` fixture in this module.
from tests.core.test_sqlite_store import test_db  # noqa: F401

pytestmark = pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(),
    reason="needs the fork start method",
)

# Generous, since a deadlocked child would otherwise hang the suite.
CHILD_TIMEOUT = 30


def _lookups(store) -> tuple[set[str], list[str], str | None]:
    entity = store.get_entity("country/USA")
    return (
        store.all_entity_ids(),
        store.lookup_code("iso3", "usa"),
        None if entity is None else entity.canonical_name,
    )


def _run_in_child(store) -> tuple[int | None, object]:
    """Fork, run lookups and close the store in the child, return its result."""
    ctx = multiprocessing.get_context("fork")
    results = ctx.SimpleQueue()

    def child() -> None:
        try:
            results.put(_lookups(store))
        except BaseException as exc:
            results.put(repr(exc))
        finally:
            store.close()

    process = ctx.Process(target=child)
    with warnings.catch_warnings():
        # Python 3.12 warns when a process with threads forks.
        warnings.simplefilter("ignore", DeprecationWarning)
        process.start()
    process.join(CHILD_TIMEOUT)
    if process.is_alive():
        process.kill()
        process.join()
        pytest.fail("child process deadlocked")
    return process.exitcode, results.get() if not results.empty() else None


@pytest.fixture
def temporary_store(request):
    database = request.getfixturevalue("test_db")
    directory = database.parent / "temporary"
    directory.mkdir()
    database = database.rename(directory / "entities.sqlite")
    store = TemporarySQLiteEntityStore(database, temp_dir=directory)
    yield store, directory
    store.close()


def test_store_built_before_fork_works_in_child_and_parent(temporary_store):
    store, directory = temporary_store
    expected = _lookups(store)

    exitcode, result = _run_in_child(store)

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
        exitcode, result = _run_in_child(store)
    finally:
        done.set()
        holder.join()

    assert exitcode == 0
    assert result == expected
    assert _lookups(store) == expected
