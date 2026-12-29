"""Tests for singleton lifecycle: configure() invalidates the default resolver."""

from __future__ import annotations

import gc
import threading
from pathlib import Path

import pytest

import resolvekit
from resolvekit._convenience import reset
from resolvekit.core.model import ResolutionResult


def _get_convenience_default() -> object:
    """Read the module-level _default variable directly."""
    import resolvekit._convenience as _c

    return _c._default


class TestSingletonInvalidation:
    def setup_method(self) -> None:
        """Ensure a clean slate before each test."""
        reset()

    def teardown_method(self) -> None:
        """Restore clean state after each test."""
        from resolvekit.core.config import _reset_config

        _reset_config()
        reset()

    def test_default_returns_resolver(self) -> None:
        """default() returns a Resolver instance."""
        from resolvekit.core.api.resolver import Resolver

        r = resolvekit.default()
        assert isinstance(r, Resolver)

    def test_default_is_singleton(self) -> None:
        """Two calls to default() return the same instance."""
        r1 = resolvekit.default()
        r2 = resolvekit.default()
        assert r1 is r2

    def test_configure_invalidates_singleton(self) -> None:
        """configure() discards the cached singleton.

        After configure(), the next call to default() builds a fresh resolver.
        """
        resolvekit.configure()
        assert _get_convenience_default() is None, "configure() opened a resolver"
        resolver = resolvekit.default()
        view = resolvekit.to("iso3")
        resolvekit.configure()
        assert _get_convenience_default() is None
        assert resolvekit.default() is not resolver
        # What was obtained from the old resolver keeps working.
        assert resolver.resolve_id("France") == "country/FRA"
        assert view.resolve("Germany") == "DEU"

    def test_configure_releases_a_resolver_that_nothing_holds(self) -> None:
        """Its connections close without waiting for the garbage collector."""
        resolver = resolvekit.default()
        resolver.warm()
        assert resolver.group("EU").contains("France")
        assert resolver.group_of(["Kenya"], source="World Bank income groups")
        assert resolver.parse("France and Germany")
        assert resolver.diagnostics.search("France")
        pools = [reader._pool for reader in resolver._readers]
        assert pools
        for thread in threading.enumerate():
            if thread.name == "resolvekit-warm":
                thread.join()
        view = resolvekit.to("iso3")
        gc.disable()
        try:
            resolvekit.configure()
            del resolver
            assert view.resolve("France") == "FRA"
            assert not any(pool._closed for pool in pools)
            del view
            assert all(pool._closed for pool in pools)
        finally:
            gc.enable()

    def test_configure_with_cache_dir_rebuilds(self, tmp_path: Path) -> None:
        """configure(cache_dir=...) invalidates and the next call rebuilds."""
        r1 = resolvekit.default()
        resolvekit.configure(cache_dir=tmp_path)
        # After configure, _default is None
        assert _get_convenience_default() is None
        # Accessing default() again triggers a rebuild
        r2 = resolvekit.default()
        from resolvekit.core.api.resolver import Resolver

        assert isinstance(r2, Resolver)
        # It's a new instance
        assert r1 is not r2

    def test_reset_discards_singleton(self) -> None:
        """reset() closes and discards the singleton."""
        resolver = resolvekit.default()
        assert _get_convenience_default() is not None
        resolvekit.reset()
        assert _get_convenience_default() is None
        with pytest.raises(RuntimeError):
            resolver.resolve("France")

    def test_resolve_after_configure_uses_new_singleton(self, tmp_path: Path) -> None:
        """Module-level resolve() after configure() uses the new resolver."""
        # Prime the singleton
        r_before = resolvekit.default()
        # Reconfigure (no real semantic change needed — just invalidate)
        resolvekit.configure(cache_dir=tmp_path)
        # Next resolve() builds a new singleton
        result = resolvekit.resolve("United States")
        r_after = resolvekit.default()
        assert r_before is not r_after
        assert result is not None

    @pytest.mark.parametrize(
        "removed",
        [{"default_to": "iso3"}, {"default_to": None}, {"on_missing": "null"}],
    )
    def test_configure_rejects_output_settings(
        self, removed: dict[str, str | None]
    ) -> None:
        with pytest.raises(TypeError, match=r"rk\.to\("):
            resolvekit.configure(**removed)  # ty: ignore[invalid-argument-type]

    def test_to_sets_the_output_after_configure(self) -> None:
        resolvekit.configure()
        assert resolvekit.to("iso3").resolve("United States") == "USA"
        result = resolvekit.resolve("United States")
        assert isinstance(result, ResolutionResult)
