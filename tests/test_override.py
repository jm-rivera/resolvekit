"""Scoped resolver dispatch, lifetime, and context propagation."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context, copy_context
from typing import cast

import pytest

import resolvekit as rk
from resolvekit import _convenience
from resolvekit._core.config import _reset_config
from resolvekit.errors import ResolverClosedError


@pytest.fixture
def country_resolvers():
    """Two resolvers, of which only the inner one has the European Union."""
    rk.reset()
    _reset_config()
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as outer,
        rk.Resolver.from_modules(
            module_ids=["geo.countries", "geo.continental_unions"], warm=False
        ) as inner,
    ):
        yield outer, inner
    rk.reset()
    _reset_config()


def test_scope_without_singleton_preserves_facade_defaults(country_resolvers):
    outer, _ = country_resolvers
    assert _convenience._default is None
    with rk.override(outer) as active:
        assert active is outer
        assert rk.default() is outer
        assert rk.resolve("European Union").entity_id is None
        assert rk.resolve("France", to="iso3") == "FRA"
        assert rk.resolve("France").entity.entity_id == "country/FRA"
        assert rk.resolve_id("France") == "country/FRA"
        assert rk.bulk(values=["France"], to="iso2") == ["FR"]
        assert rk.entity("country/FRA").entity_id == "country/FRA"
    assert _convenience._default is None
    assert outer.resolve("France", to="iso2") == "FR"


def test_nesting_restores_on_exception_and_keeps_instances_open(country_resolvers):
    outer, inner = country_resolvers
    baseline = rk.default()
    with rk.override(outer):
        with (
            pytest.raises(RuntimeError, match="exception in scope"),
            rk.override(inner),
        ):
            assert rk.resolve("European Union").entity_id == "EuropeanUnion"
            raise RuntimeError("exception in scope")
        assert rk.resolve("European Union").entity_id is None
        with (
            pytest.raises(TypeError, match="resolver must be a Resolver"),
            rk.override(cast(rk.Resolver, None)),
        ):
            pytest.fail("Expected rejection before entering the scope")
        assert rk.default() is outer
        assert inner.resolve("European Union").entity_id == "EuropeanUnion"
        inner.close()
        with pytest.raises(ResolverClosedError), rk.override(inner):
            pytest.fail("Expected rejection before binding the closed resolver")
        assert rk.default() is outer
    assert rk.default() is baseline
    assert outer.resolve("France").entity_id == "country/FRA"


def test_config_and_reset_own_only_the_process_default(country_resolvers):
    outer, _ = country_resolvers
    baseline = rk.default()
    with rk.override(outer):
        rk.configure()
        assert baseline.resolve_id("France") == "country/FRA"
        assert rk.resolve("European Union").entity_id is None
        rk.reset()
        assert rk.default() is outer
        assert outer.resolve_id("France") == "country/FRA"
    assert rk.default() is not baseline
    assert rk.resolve("France").entity_id == "country/FRA"


def test_reset_does_not_close_the_default_under_a_call(monkeypatch):
    rk.reset()
    get_default = _convenience._get_default
    taken = []

    def interrupted():
        # Another thread calls reset() before this one uses its resolver.
        taken.append(get_default())
        if len(taken) == 1:
            rk.reset()
        return taken[-1]

    monkeypatch.setattr(_convenience, "_get_default", interrupted)
    assert rk.resolve_id("France") == "country/FRA"
    assert len(taken) == 2
    with pytest.raises(ResolverClosedError):
        taken[0].resolve("France")
    assert taken[1].resolve_id("France") == "country/FRA"


def test_a_call_on_a_default_that_the_caller_holds_fails_after_reset():
    with rk.override(rk.default()):
        rk.reset()
        with pytest.raises(ResolverClosedError):
            rk.resolve_id("France")


def test_async_siblings_and_child_task_context(country_resolvers):
    outer, inner = country_resolvers

    async def verify():
        baseline = rk.default()
        release = asyncio.Event()
        seen = asyncio.Queue()

        async def sample(expected):
            with rk.override(expected):
                await seen.put(rk.default())
                await release.wait()
                return rk.default()

        tasks = [asyncio.create_task(sample(resolver)) for resolver in (outer, inner)]
        assert {await seen.get(), await seen.get()} == {outer, inner}
        assert rk.default() is baseline
        release.set()
        assert await asyncio.gather(*tasks) == [outer, inner]

        child_release = asyncio.Event()

        async def child():
            await child_release.wait()
            return rk.default()

        with rk.override(outer):
            child_task = asyncio.create_task(child())
        assert rk.default() is baseline
        child_release.set()
        assert await child_task is outer

        started = asyncio.Event()

        async def cancel_me():
            with pytest.raises(asyncio.CancelledError), rk.override(outer):
                started.set()
                await asyncio.Event().wait()
            return rk.default()

        cancelled = asyncio.create_task(cancel_me())
        await started.wait()
        cancelled.cancel()
        assert await cancelled is baseline

    asyncio.run(verify())


def test_thread_propagation_is_explicit(country_resolvers):
    outer, _ = country_resolvers
    baseline = rk.default()

    async def verify():
        with rk.override(outer), ThreadPoolExecutor(max_workers=1) as pool:
            assert await asyncio.to_thread(rk.default) is outer
            assert pool.submit(Context().run, rk.default).result(timeout=5) is baseline
            assert (
                pool.submit(copy_context().run, rk.default).result(timeout=5) is outer
            )
            assert pool.submit(Context().run, rk.default).result(timeout=5) is baseline

    asyncio.run(verify())


def test_output_view_stays_bound_to_override(country_resolvers):
    countries, _ = country_resolvers
    with (
        rk.Resolver.from_modules(
            module_ids=["geo.continents"], warm=False
        ) as continents,
        rk.override(continents),
    ):
        with rk.override(countries):
            view = rk.to("iso2")
        assert view.resolve("France") == "FR"


@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork is unavailable")
def test_fork_rejects_inherited_scopes_and_replaces_locked_singleton():
    # Isolate the intentional fork from any threads owned by the test runner.
    result = subprocess.run(
        [sys.executable, __file__],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _fork_scenario() -> None:
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as outer,
        rk.Resolver.from_modules(module_ids=["geo.continents"], warm=False) as inner,
    ):
        locking = threading.Event()
        release = threading.Event()

        def hold_lock() -> None:
            with _convenience._lock:
                locking.set()
                release.wait()

        worker = threading.Thread(target=hold_lock)
        worker.start()
        try:
            assert locking.wait(timeout=5)
            with rk.override(outer):
                copied = copy_context()
                with rk.override(inner):
                    child = os.fork()
                    if child == 0:
                        # Give the child a bound even if the inherited lock deadlocks.
                        signal.alarm(10)
                        rk.reset()
                        with pytest.raises(
                            RuntimeError, match="inherited across a fork"
                        ):
                            rk.resolve("France")
                        with pytest.raises(
                            RuntimeError, match="inherited across a fork"
                        ):
                            copied.run(rk.default)
                        with (
                            rk.Resolver.from_modules(
                                module_ids=["geo.countries"], warm=False
                            ) as local,
                            rk.override(local),
                        ):
                            assert rk.default() is local
                            assert rk.resolve_id("France") == "country/FRA"
                    else:
                        assert rk.default() is inner
                if child == 0:
                    # Restoring the inner token must not revive the outer resolver.
                    with pytest.raises(RuntimeError, match="inherited across a fork"):
                        rk.default()
                else:
                    assert rk.default() is outer
            if child == 0:
                assert rk.resolve_id("France") == "country/FRA"
                os._exit(0)
            assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
        finally:
            release.set()
            worker.join(timeout=5)


if __name__ == "__main__":
    _fork_scenario()
