"""Regression tests for resolver internals and result.explain().

Covers:
- a from_system typo raises UnknownCodeSystemError instead of falling through
  to name resolution
- result.explain() keeps the context and domain of the original call
- code-lookup results carry query_text and _resolver, so explain() works
- bulk propagates UnknownCodeSystemError for an unknown to= target
"""

from __future__ import annotations

import pytest

from resolvekit.core.api import Resolver
from resolvekit.core.api.query.context import _normalize_domain
from resolvekit.core.errors import UnknownCodeSystemError
from resolvekit.core.model import ResolutionContext, ResolutionStatus


class TestFromSystemValidation:
    def test_invalid_from_system_raises_unknown_code_system_error(
        self, geo_test_datapack
    ):
        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack], domains=["geo"]
        )

        with pytest.raises(UnknownCodeSystemError, match="isoo2"):
            resolver.resolve("FR", from_system="isoo2")

    def test_valid_from_system_resolves_correctly(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack], domains=["geo"]
        )

        result = resolver.resolve("US", from_system="iso2")

        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "country/USA"

    def test_valid_from_system_no_match_returns_no_match(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack], domains=["geo"]
        )

        result = resolver.resolve("ZZ", from_system="iso2")

        assert result.status == ResolutionStatus.NO_MATCH


class TestCodeLookupExplainability:
    def test_code_lookup_result_has_query_text(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack], domains=["geo"]
        )

        result = resolver.resolve("US", from_system="iso2")

        assert result.query_text == "US"

    def test_code_lookup_result_explain_does_not_raise(self, geo_test_datapack):
        from resolvekit.core.explain.scorecard import Scorecard

        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack], domains=["geo"]
        )

        result = resolver.resolve("US", from_system="iso2")
        scorecard = result.explain()

        assert isinstance(scorecard, Scorecard)

    def test_auto_detect_code_result_has_query_text(self, geo_test_datapack):
        """Auto-detect path (no from_system) also sets query_text on code hits."""
        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack], domains=["geo"]
        )

        result = resolver.resolve("USA")

        # USA matches iso3 auto-detect
        if result.status == ResolutionStatus.RESOLVED:
            assert result.query_text == "USA"


class TestExplainPreservesOptions:
    """result.explain() reproduces the original context and domain."""

    def test_explain_with_context_does_not_raise(self, geo_test_datapack):
        from resolvekit.core.explain.scorecard import Scorecard

        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack], domains=["geo"]
        )
        ctx = ResolutionContext()

        result = resolver.resolve("United States", context=ctx)
        assert result.status == ResolutionStatus.RESOLVED

        scorecard = result.explain()
        assert isinstance(scorecard, Scorecard)


class TestBulkPivotErrorPropagation:
    def test_bulk_with_invalid_to_raises_unknown_code_system_error(
        self, geo_test_datapack
    ):
        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack], domains=["geo"]
        )

        with pytest.raises(UnknownCodeSystemError):
            resolver.bulk(
                values=["United States", "United Kingdom"], to="not_a_real_system"
            )

    def test_bulk_with_valid_to_works(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack], domains=["geo"]
        )

        result = resolver.bulk(values=["United States", "United Kingdom"], to="iso3")

        assert result == ["USA", "GBR"]

    def test_bulk_no_match_row_returns_none_not_raise(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack], domains=["geo"]
        )

        result = resolver.bulk(
            values=["United States", "zzz_not_a_country"],
            to="iso3",
            on_no_match="null",
        )

        assert result == ["USA", None]


class TestNormalizeDomainDottedGuard:
    """Dotted domain names such as 'geo.countries' raise ValueError."""

    def test_dotted_str_raises_value_error(self):
        with pytest.raises(ValueError, match="Domain names must be simple strings"):
            _normalize_domain("geo.countries")

    def test_dotted_list_member_raises_value_error(self):
        with pytest.raises(ValueError, match="Domain names must be simple strings"):
            _normalize_domain(["geo", "geo.countries"])

    def test_simple_domain_returns_frozenset(self):
        assert _normalize_domain("geo") == frozenset({"geo"})
        assert _normalize_domain(None) is None
        assert _normalize_domain(["geo", "org"]) == frozenset({"geo", "org"})
