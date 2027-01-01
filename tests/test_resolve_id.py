"""Tests for resolve_id() ``on_ambiguous`` and numeric input coercion."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from resolvekit._core.api.output_spec import UNSET
from resolvekit._core.errors import AmbiguousResolutionError
from resolvekit._core.model import (
    CandidateSummary,
    ResolutionResult,
    ResolutionStatus,
)


def _make_ambiguous_result(top_id: str = "country/USA") -> ResolutionResult:
    return ResolutionResult(
        query_text="United",
        status=ResolutionStatus.AMBIGUOUS,
        entity_id=None,
        score=None,
        candidates=[
            CandidateSummary(entity_id=top_id, score=0.7),
            CandidateSummary(entity_id="country/GBR", score=0.6),
        ],
    )


class TestResolveIdOnAmbiguous:
    @pytest.fixture
    def resolver(self, geo_test_datapack: Any) -> Any:
        from resolvekit._core.api.resolver import Resolver

        return Resolver.from_datapacks(datapack_paths=[geo_test_datapack])

    def test_resolved_returns_entity_id(self, resolver: Any) -> None:
        result = resolver.resolve_id("United States")
        assert result == "country/USA"

    def test_no_match_returns_none(self, resolver: Any) -> None:
        result = resolver.resolve_id("xyzzy_no_such_entity_12345")
        assert result is None

    def test_default_on_ambiguous_raises(self, resolver: Any) -> None:
        ambiguous = _make_ambiguous_result()
        with (
            patch.object(resolver, "resolve", return_value=ambiguous),
            pytest.raises(AmbiguousResolutionError),
        ):
            resolver.resolve_id("United")

    def test_on_ambiguous_null_returns_none(self, resolver: Any) -> None:
        ambiguous = _make_ambiguous_result()
        with patch.object(resolver, "resolve", return_value=ambiguous):
            result = resolver.resolve_id("United", on_ambiguous="null")
        assert result is None

    def test_on_ambiguous_best_returns_top_candidate(self, resolver: Any) -> None:
        ambiguous = _make_ambiguous_result(top_id="country/USA")
        with patch.object(resolver, "resolve", return_value=ambiguous):
            result = resolver.resolve_id("United", on_ambiguous="best")
        assert result == "country/USA"

    def test_on_ambiguous_best_empty_candidates_returns_none(
        self, resolver: Any
    ) -> None:
        empty_ambiguous = ResolutionResult(
            query_text="United",
            status=ResolutionStatus.AMBIGUOUS,
            entity_id=None,
            candidates=[],
        )
        with patch.object(resolver, "resolve", return_value=empty_ambiguous):
            result = resolver.resolve_id("United", on_ambiguous="best")
        assert result is None


class TestModuleLevelResolveId:
    def test_resolve_id_returns_string(self) -> None:
        import resolvekit

        result = resolvekit.resolve_id("United States")
        assert isinstance(result, str)
        assert result == "country/USA"

    def test_resolve_id_returns_none_for_no_match(self) -> None:
        import resolvekit

        result = resolvekit.resolve_id("xyzzy_no_such_entity_99999")
        assert result is None

    def test_resolve_id_on_ambiguous_null_at_module_level(self) -> None:
        import resolvekit

        mock_resolver = MagicMock()
        mock_resolver.resolve_id.return_value = None

        with patch("resolvekit._convenience._get_default", return_value=mock_resolver):
            result = resolvekit.resolve_id("United", on_ambiguous="null")

        mock_resolver.resolve_id.assert_called_once_with(
            "United",
            on_ambiguous="null",
            from_system=None,
            domain=None,
            context=None,
            timeout=None,
            min_tier=None,
            prefer_types=UNSET,
        )
        assert result is None


class TestResolveIdIntegration:
    @pytest.fixture
    def resolver(self, geo_test_datapack: Any) -> Any:
        from resolvekit._core.api.resolver import Resolver

        return Resolver.from_datapacks(datapack_paths=[geo_test_datapack])

    def test_raise_is_default(self, resolver: Any) -> None:
        import inspect as _inspect

        sig = _inspect.signature(resolver.resolve_id)
        default = sig.parameters["on_ambiguous"].default
        assert default == "raise"

    def test_resolve_id_iso2_known(self, resolver: Any) -> None:
        result = resolver.resolve_id("US")
        assert result == "country/USA"

    def test_resolve_id_lowercase_iso2_with_from_system(self, resolver: Any) -> None:
        """Lowercase ISO-2 resolves with an explicit ``from_system``.

        The shape regex in ``code_lookup`` is case-insensitive. Without
        ``from_system``, the geo pack's ``short_alpha_code_allowed`` gates
        ``resolve_id("us")``.
        """
        assert resolver.resolve_id("us", from_system="iso2") == "country/USA"

    def test_resolve_id_lowercase_iso3_with_from_system(self, resolver: Any) -> None:
        assert resolver.resolve_id("usa", from_system="iso3") == "country/USA"


def _bundled_geo_available() -> bool:
    try:
        from resolvekit import Resolver

        r = Resolver.from_modules(module_ids=["geo.countries"])
        r.close()
        return True
    except Exception:
        return False


_BUNDLED = _bundled_geo_available()
bundled = pytest.mark.skipif(
    not _BUNDLED, reason="bundled geo.countries data not available"
)


@bundled
class TestNumericCoercionResolveId:
    @pytest.fixture(scope="class")
    def resolver(self) -> Any:
        from resolvekit._core.api.resolver import Resolver

        r = Resolver.from_modules(module_ids=["geo.countries"])
        yield r
        r.close()

    def test_int_resolves_usa(self, resolver: Any) -> None:
        """840 is the iso_numeric code of the USA."""
        assert resolver.resolve_id(840, from_system="iso_numeric") == "country/USA"

    def test_integral_float_resolves_usa(self, resolver: Any) -> None:
        assert resolver.resolve_id(840.0, from_system="iso_numeric") == "country/USA"

    def test_none_returns_none(self, resolver: Any) -> None:
        assert resolver.resolve_id(None) is None

    def test_bool_raises_type_error(self, resolver: Any) -> None:
        """bool is an int subclass, so it needs its own check or True reads as '1'."""
        with pytest.raises(TypeError, match="bool"):
            resolver.resolve_id(True)
        with pytest.raises(TypeError, match="bool"):
            resolver.resolve_id(False)

    def test_bytes_raises_type_error(self, resolver: Any) -> None:
        with pytest.raises(TypeError):
            resolver.resolve_id(b"840")

    def test_list_raises_type_error_with_bulk_hint(self, resolver: Any) -> None:
        with pytest.raises(TypeError, match="bulk"):
            resolver.resolve_id(["840"])

    def test_module_level_resolve_id_int(self) -> None:
        import resolvekit as rk

        assert rk.resolve_id(840, from_system="iso_numeric") == "country/USA"

    def test_module_level_resolve_id_integral_float(self) -> None:
        import resolvekit as rk

        assert rk.resolve_id(840.0, from_system="iso_numeric") == "country/USA"

    def test_resolver_int_coercion_consistent_with_string(self, resolver: Any) -> None:
        r_str = resolver.resolve("840", to=None, from_system="iso_numeric")
        r_int = resolver.resolve(840, to=None, from_system="iso_numeric")
        assert r_int.entity_id == r_str.entity_id
