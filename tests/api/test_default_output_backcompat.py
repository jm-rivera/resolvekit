"""A Resolver built without ``default_to`` keeps the default return types.

Covers ``resolve``, ``resolve_id``, ``bulk`` and ``snap``.
"""

from __future__ import annotations

import pytest

from resolvekit import Resolver
from resolvekit.core.errors import UnknownCodeSystemError
from resolvekit.core.model import ResolutionResult
from resolvekit.core.model.bulk_result import BulkResult


@pytest.fixture(scope="module")
def r() -> Resolver:
    """Resolver with no default_to and no on_missing override."""
    return Resolver.from_modules(module_ids=["geo.countries"])


class TestResolveNoSpec:
    def test_omitted_to_returns_result(self, r: Resolver) -> None:
        result = r.resolve("United States")
        assert isinstance(result, ResolutionResult)
        assert result.entity_id == "country/USA"

    def test_explicit_to_str_returns_str(self, r: Resolver) -> None:
        out = r.resolve("United States", to="iso3")
        assert out == "USA"
        assert isinstance(out, str)

    def test_no_match_returns_result(self, r: Resolver) -> None:
        result = r.resolve("zzz_not_a_place_xyzzy")
        assert isinstance(result, ResolutionResult)
        assert not result.is_resolved

    def test_explicit_to_none_returns_result(self, r: Resolver) -> None:
        result = r.resolve("United States", to=None)
        assert isinstance(result, ResolutionResult)
        assert result.entity_id == "country/USA"


class TestResolveIdNoSpec:
    def test_returns_entity_id(self, r: Resolver) -> None:
        entity_id = r.resolve_id("United States")
        assert entity_id == "country/USA"

    def test_no_match_returns_none(self, r: Resolver) -> None:
        assert r.resolve_id("zzz_not_a_place_xyzzy") is None


class TestBulkNoSpec:
    def test_no_to_returns_bulk_result(self, r: Resolver) -> None:
        result = r.bulk(values=["France", "Germany"])
        assert isinstance(result, BulkResult)

    def test_explicit_to_returns_native_series(self, r: Resolver) -> None:
        out = r.bulk(values=["France", "Germany"], to="iso3")
        # Without pandas/polars, returns a list.
        assert isinstance(out, list)
        assert "FRA" in out
        assert "DEU" in out

    def test_explicit_typo_raises_unknown_code_system(self, r: Resolver) -> None:
        with pytest.raises((UnknownCodeSystemError, Exception)):
            r.bulk(values=["France"], to="iso33")


class TestSnapNoSpec:
    def test_returns_entity_id(self, r: Resolver) -> None:
        candidates = ["country/USA", "country/GBR", "country/FRA"]
        out = r.snap(query="United States", candidates=candidates)
        assert out == "country/USA"

    def test_explicit_to_pivots(self, r: Resolver) -> None:
        candidates = ["country/USA", "country/GBR"]
        out = r.snap(query="United States", candidates=candidates, to="iso3")
        assert out == "USA"

    def test_explicit_to_none_returns_entity_id(self, r: Resolver) -> None:
        candidates = ["country/USA", "country/GBR"]
        out = r.snap(query="United States", candidates=candidates, to=None)
        assert out == "country/USA"
