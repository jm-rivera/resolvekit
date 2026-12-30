"""Private catalogue lifetime is shared, runtime state is not."""

import multiprocessing
import threading
import warnings
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial

import pytest

from resolvekit import Resolver
from resolvekit._core.model import ReasonCode
from resolvekit._core.store._sqlite_pool import SQLitePool
from resolvekit.capabilities import Candidate, Capability, Catalogue, DefaultMatching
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


@pytest.mark.parametrize("augmented", [False, True])
def test_unread_names_leave_the_resolver_usable(augmented):
    """Each iterator used to hold one of the two connections."""
    rows = [{"id": f"{i:04}", "name": f"Depot {i:04}"} for i in range(2000)]
    expected = [(row["name"], f"custom/{row['id']}") for row in rows]
    with Resolver.from_records(
        rows, id="id", name="name", cache=False, warm=False
    ) as base:
        resolver = base
        if augmented:
            resolver = base.augment(
                [{"name": "Depot 0007", "alias": "Lucky"}],
                link_on=["name"],
                add_aliases="alias",
                cache=False,
            )
            expected.append(("Lucky", "custom/0007"))
        unread = [resolver.names() for _ in range(3)]
        found: list[object] = []

        def read_and_query() -> None:
            found.extend(next(names) for names in unread)
            found.append(resolver.resolve_id("Depot 1999"))

        # A daemon thread, so that a failure does not keep the test run waiting.
        reader = threading.Thread(target=read_and_query, daemon=True)
        reader.start()
        reader.join(10)
        assert found == [expected[0]] * 3 + ["custom/1999"]
        assert list(resolver.names()) == expected
        if augmented:
            resolver.close()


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


class _Own(Capability):
    """Suggests France for every text, and is asked to order what was found."""

    def search(self, question):
        return [Candidate(id="country/FRA", score=0.6)]

    def rerank(self, question):
        return None


@dataclass(frozen=True)
class _Reads(Capability):
    """Reads the catalogue for each question."""

    bulk: bool
    catalogue: Catalogue | None = None

    @contextmanager
    def open(self, catalogue):
        yield (_ReadsInBulk if self.bulk else _Reads)(self.bulk, catalogue)

    def search(self, question):
        self.catalogue.allowed(question)
        return []

    def rerank(self, question):
        self.catalogue.get(["country/FRA"])


class _ReadsInBulk(_Reads):
    """Has no error of a single question, only of the whole call."""

    def search_bulk(self, questions):
        return {question: self.search(question) for question in questions}

    def rerank_bulk(self, questions):
        return {question: self.rerank(question) for question in questions}


def _open_bundled(*own):
    return Resolver.auto(warm=False, capabilities=[DefaultMatching(), *own])


def _open_records():
    return Resolver.from_records(
        [{"name": "Aster Marine Works"}], name="name", cache=False, warm=False
    )


@pytest.mark.parametrize(
    ("open_resolver", "lookup"),
    [
        (_open_bundled, lambda r: r.resolve("Frnace")),
        (_open_bundled, lambda r: r.resolve("who")),
        (_open_bundled, lambda r: r.resolve("Russia", context={"country": "FR"})),
        (_open_bundled, lambda r: r.resolve("Germny Republic")),
        (
            _open_bundled,
            lambda r: r.resolve("Newe Zealandd", context={"country": "FR"}),
        ),
        (_open_bundled, lambda r: r.bulk(values=["Frnace"], on_error="null")),
        (
            _open_bundled,
            lambda r: r.bulk(
                values=["Frnace"],
                context={"parent_ids": ["EuropeanUnion"], "as_of": "2010-01-01"},
                on_error="null",
            ),
        ),
        (_open_bundled, lambda r: r.entity("country/FRA")),
        (_open_bundled, lambda r: r.parse("Knya and WHO")),
        (lambda: _open_bundled(_Own()), lambda r: r.resolve("Frnace")),
        (
            lambda: _open_bundled(_Own()),
            lambda r: r.bulk(values=["Frnace"], on_error="null"),
        ),
        *(
            (partial(_open_bundled, _Reads(bulk=bulk)), lookup)
            for bulk in (False, True)
            for lookup in (
                lambda r: r.resolve(
                    "Zorblax land", context={"entity_types": ["geo.country"]}
                ),
                lambda r: r.suggest("Fran"),
            )
        ),
        (_open_records, lambda r: r.resolve("Aster Marin Works")),
    ],
)
def test_a_lookup_that_close_interrupts_raises(monkeypatch, open_resolver, lookup):
    """close() cancels the wait for a connection, at any read of a lookup."""
    acquire = SQLitePool.acquire
    reads, interrupted = 0, 0

    def acquire_or_cancel(pool):
        nonlocal reads
        reads += 1
        if reads == interrupted:
            resolver.close()
            raise ResolverClosedError("closed")
        return acquire(pool)

    # A new resolver for each, because the stores keep what they have read.
    while True:
        interrupted += 1
        with open_resolver() as resolver, monkeypatch.context() as patch:
            reads = 0
            patch.setattr(SQLitePool, "acquire", acquire_or_cancel)
            try:
                lookup(resolver)
            except ResolverClosedError:
                continue
            assert reads < interrupted, "the error was lost"
            break
    assert interrupted > 1


@pytest.mark.parametrize("bulk", [False, True])
def test_another_closed_resolver_fails_only_the_capability(bulk):
    with _open_records() as other:
        pass

    class Ask(Capability):
        def search(self, question):
            if question.text == "weather baloon":
                other.resolve(question.text)
            return []

    class AskInBulk(Ask):
        def search_bulk(self, questions):
            return {question: self.search(question) for question in questions}

    with _open_bundled(AskInBulk() if bulk else Ask()) as resolver:
        failed, unrelated = resolver.bulk(
            values=["weather baloon", "sky lantern"], on_error="null"
        )
        assert failed.reasons == (ReasonCode.CAPABILITY_FAILED,)
        # One error in a bulk method fails its whole batch.
        assert (ReasonCode.CAPABILITY_FAILED in unrelated.reasons) is bulk
        assert resolver.resolve_id("France") == "country/FRA"
