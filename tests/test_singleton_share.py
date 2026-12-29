"""Tests for singleton lifecycle: configure() invalidates the default resolver."""

from __future__ import annotations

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
        reset()

    def teardown_method(self) -> None:
        from resolvekit.core.config import _reset_config

        _reset_config()
        reset()

    def test_default_returns_resolver(self) -> None:
        from resolvekit.core.api.resolver import Resolver

        r = resolvekit.default()
        assert isinstance(r, Resolver)

    def test_default_is_singleton(self) -> None:
        r1 = resolvekit.default()
        r2 = resolvekit.default()
        assert r1 is r2

    def test_configure_invalidates_singleton(self) -> None:
        """configure() discards the cached singleton."""
        resolvekit.default()
        resolvekit.configure()
        assert _get_convenience_default() is None

    def test_configure_with_cache_dir_rebuilds(self, tmp_path: Path) -> None:
        r1 = resolvekit.default()
        resolvekit.configure(cache_dir=tmp_path)
        assert _get_convenience_default() is None
        r2 = resolvekit.default()
        from resolvekit.core.api.resolver import Resolver

        assert isinstance(r2, Resolver)
        assert r1 is not r2

    def test_reset_discards_singleton(self) -> None:
        resolvekit.default()
        assert _get_convenience_default() is not None
        resolvekit.reset()
        assert _get_convenience_default() is None

    def test_resolve_after_configure_uses_new_singleton(self, tmp_path: Path) -> None:
        r_before = resolvekit.default()
        resolvekit.configure(cache_dir=tmp_path)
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
