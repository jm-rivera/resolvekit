"""Private catalogue lifetime is shared, runtime state is not."""

import multiprocessing
import threading
import warnings

import pytest

from resolvekit import Resolver
from resolvekit.errors import ResolverClosedError


@pytest.mark.parametrize("parent_first", [False, True])
def test_private_catalogue_lifetime(parent_first):
    parent = Resolver.from_records(
        [{"name": "North", "sku": "018"}],
        name="name",
        codes=["sku"],
        cache=False,
        warm=False,
    )
    child = parent.augment(
        [{"sku": "018", "alias": "Northwind"}],
        link_on=["sku"],
        add_aliases="alias",
        cache=False,
    )
    base, overlay = (p.load_path for p in child._selection.packs)
    first, last = (parent, child) if parent_first else (child, parent)
    first.close()
    first.close()
    assert base.is_dir()
    assert overlay.is_dir() == parent_first
    with last:
        assert last.resolve_id("Northwind" if parent_first else "North") == "custom/0"
    assert not base.exists()
    assert not overlay.exists()


@pytest.mark.parametrize("background", [True, False])
def test_close_defers_cleanup_until_private_store_warmup_finishes(
    monkeypatch, background
):
    resolver = Resolver.from_records(
        [{"name": "North"}], name="name", cache=False, warm=False
    )
    path = resolver._selection.bases[0].load_path
    started, finish = threading.Event(), threading.Event()

    def warm():
        started.set()
        finish.wait(5)

    retired = threading.Event()
    close_runtime = resolver._close_runtime

    def close():
        close_runtime()
        retired.set()

    monkeypatch.setattr(resolver, "_close_runtime", close)
    monkeypatch.setattr(resolver._runner, "warm", warm)
    if background:
        resolver._start_background_warmup()
    else:
        threading.Thread(target=resolver.warm).start()
    assert started.wait(5)
    closer = threading.Thread(target=resolver.close)
    closer.start()
    try:
        closer.join(2)
        assert not closer.is_alive()
        assert path.is_dir()
        assert not retired.is_set()
        with pytest.raises(ResolverClosedError):
            resolver.resolve("North")
    finally:
        finish.set()
        closer.join(5)
    assert retired.wait(5)
    assert not path.exists()


def test_last_streaming_reader_retains_private_directory():
    resolver = Resolver.from_records([{"name": "North"}], name="name", cache=False)
    path = resolver._selection.bases[0].load_path
    names = resolver._runner.store_for_domain("custom").iter_names()
    next(names)
    resolver.close()
    assert path.is_dir()
    list(names)
    assert not path.exists()


def test_private_reopen_reserves_parent_data_before_open(monkeypatch):
    parent = Resolver.from_records(
        [{"name": "North", "sku": "018"}],
        name="name",
        codes=["sku"],
        cache=False,
        warm=False,
    )
    original = Resolver.from_datapacks
    path = parent._selection.bases[0].load_path

    def close_and_open(**kwargs):
        parent.close()
        assert path.is_dir()
        return original(**kwargs)

    monkeypatch.setattr(Resolver, "from_datapacks", close_and_open)
    with parent.augment(
        [{"sku": "018", "alias": "Northwind"}],
        link_on=["sku"],
        add_aliases="alias",
        cache=False,
    ) as child:
        assert child.resolve_id("Northwind") == "custom/0"
    assert not path.exists()


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(),
    reason="needs the fork start method",
)
def test_child_queries_and_closes_an_inherited_resolver():
    resolver = Resolver.from_records(
        [{"name": "North"}], name="name", cache=False, warm=False
    )
    path = resolver._selection.bases[0].load_path
    context = multiprocessing.get_context("fork")
    results = context.SimpleQueue()

    def child() -> None:
        try:
            resolver.warm()
            found = resolver.resolve_id("North")
            pools = [reader._pool for reader in resolver._opened.readers]
            resolver.close()
            results.put((found, sum(len(pool._live) for pool in pools)))
        except BaseException as exc:
            results.put(repr(exc))

    process = context.Process(target=child)
    # Fork while another thread's operation holds the admission lock.
    with resolver._call_lock, warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        process.start()
    process.join(30)
    if process.is_alive():
        process.kill()
        process.join()
        pytest.fail("child process deadlocked")
    assert results.get() == ("custom/0", 0)
    assert path.is_dir()
    assert resolver.resolve_id("North") == "custom/0"
    resolver.close()
    assert not path.exists()


def test_draining_pool_opens_spare_connections_but_never_waits():
    import sqlite3

    from resolvekit._core.store._sqlite_pool import SQLitePool

    pool = SQLitePool(1, lambda: sqlite3.connect(":memory:"))
    pool._reset_after_fork()
    pool.stop_waiting()
    lease = pool.acquire()
    with pytest.raises(ResolverClosedError):
        pool.acquire()
    pool.release(lease)
    pool.close()


def test_close_cancels_wait_for_sole_connection_and_drains_iterator(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing

    from resolvekit._core.store.sqlite import SQLiteTuning

    with Resolver.from_records(
        [{"name": "North", "sku": "CF17"}, {"name": "South", "sku": "BW20"}],
        name="name",
        codes=["sku"],
        cache=False,
        warm=False,
        sqlite_tuning=SQLiteTuning(pool_size=1),
    ) as resolver:
        path = resolver._selection.bases[0].load_path
        store = resolver._runner.store_for_domain("custom")
        waiting = threading.Event()
        condition = store._pool._available
        original_wait = condition.wait

        def notify_wait(timeout=None):
            waiting.set()
            return original_wait(timeout)

        monkeypatch.setattr(condition, "wait", notify_wait)
        with ThreadPoolExecutor(1) as pool, closing(store.iter_names()) as names:
            next(names)
            pending = pool.submit(
                resolver.bulk, values=["CF17"], from_system="sku", to="name"
            )
            assert waiting.wait(5)
            resolver.close()
            with pytest.raises(ResolverClosedError):
                pending.result(timeout=5)
            assert path.is_dir()
            next(names)
        assert not path.exists()


def test_close_releases_private_store_even_if_cache_eviction_fails(monkeypatch):
    from resolvekit._core.parse import automaton

    resolver = Resolver.from_records(
        [{"name": "North"}], name="name", cache=False, warm=False
    )
    path = resolver._selection.bases[0].load_path

    def fail(store):
        raise RuntimeError("eviction failed")

    monkeypatch.setattr(automaton, "invalidate", fail)
    with pytest.raises(RuntimeError, match="eviction failed"):
        resolver.close()
    assert not path.exists()


def test_directory_without_readers_is_released_on_close(tmp_path):
    from resolvekit._core.api.loading.selection import SharedDirectory
    from resolvekit._core.catalogue.opened import OpenedCatalogue

    private = tmp_path / "private"
    private.mkdir()
    resolver = Resolver.from_records(
        [{"name": "North"}], name="name", cache=False, warm=False
    )
    opened, resolver._opened = resolver._opened, OpenedCatalogue()
    resolver._retain_directory(SharedDirectory(private))
    resolver._opened = opened
    assert private.is_dir()
    resolver.close()
    assert not private.exists()
