"""Tests for per-row bulk context.

Covers:
- Scalar context broadcasts correctly across all rows
- Per-row context dict (Series values) disambiguates each row independently
- Mixed scalar + per-row dict works
- Per-row column length != values length raises ValueError
- _cache_key equal for two structurally-equal ResolutionContext objects
- Per-row context does not thrash: two rows, two contexts, both correct
- Bulk deduplicates by value and typed context content

Pandas and polars paths are tested for basic per-row disambiguation parity.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import polars as pl
import pytest

from resolvekit import Resolver, override
from resolvekit._core.api.cache import _QueryCache
from resolvekit._core.model import ResolutionContext, ResolutionResult, ResolutionStatus
from resolvekit._core.model.result import ReasonCode


def _resolved(entity_id: str = "country/FRA") -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id=entity_id,
        score=0.95,
        reasons=(ReasonCode.EXACT_NAME_MATCH,),
    )


def _no_match() -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        reasons=(ReasonCode.NO_CANDIDATES,),
    )


class TestCacheKey:
    def test_equal_contexts_have_equal_cache_key(self) -> None:
        a = ResolutionContext(country="FR")
        b = ResolutionContext(country="FR")
        assert a._cache_key() == b._cache_key()

    def test_distinct_contexts_have_distinct_cache_key(self) -> None:
        a = ResolutionContext(country="FR")
        b = ResolutionContext(country="DE")
        assert a._cache_key() != b._cache_key()

    def test_none_represented_consistently(self) -> None:
        a = ResolutionContext()
        b = ResolutionContext()
        assert a._cache_key() == b._cache_key()

    def test_entity_types_in_key(self) -> None:
        a = ResolutionContext(entity_types=frozenset({"geo.city"}))
        b = ResolutionContext(entity_types=frozenset({"geo.city"}))
        assert a._cache_key() == b._cache_key()

    def test_attributes_sorted_in_key(self) -> None:
        a = ResolutionContext(attributes={"b": 2, "a": 1})
        b = ResolutionContext(attributes={"a": 1, "b": 2})
        assert a._cache_key() == b._cache_key()

    def test_cache_key_is_hashable(self) -> None:
        ctx = ResolutionContext(country="FR", entity_types=frozenset({"geo.city"}))
        key = ctx._cache_key()
        assert hash(key) is not None
        _ = {key: "value"}  # usable as dict key


class TestQueryCacheContentKey:
    def test_equal_contexts_share_cache_entry(self) -> None:
        cache = _QueryCache(maxsize=8)
        result = _resolved()
        ctx_a = ResolutionContext(country="FR")
        ctx_b = ResolutionContext(country="FR")

        call_count = 0

        def _inner() -> ResolutionResult:
            nonlocal call_count
            call_count += 1
            return result

        cache.get_or_call(raw_text="Paris", context=ctx_a, domains=None, inner=_inner)
        cache.get_or_call(raw_text="Paris", context=ctx_b, domains=None, inner=_inner)
        assert call_count == 1

    def test_distinct_contexts_produce_distinct_entries(self) -> None:
        cache = _QueryCache(maxsize=8)
        ctx_fr = ResolutionContext(country="FR")
        ctx_us = ResolutionContext(country="US")
        call_count = 0

        def _inner() -> ResolutionResult:
            nonlocal call_count
            call_count += 1
            return _resolved()

        cache.get_or_call(raw_text="Paris", context=ctx_fr, domains=None, inner=_inner)
        cache.get_or_call(raw_text="Paris", context=ctx_us, domains=None, inner=_inner)
        assert call_count == 2

    def test_none_context_key_is_stable(self) -> None:
        cache = _QueryCache(maxsize=8)
        call_count = 0

        def _inner() -> ResolutionResult:
            nonlocal call_count
            call_count += 1
            return _resolved()

        cache.get_or_call(raw_text="US", context=None, domains=None, inner=_inner)
        cache.get_or_call(raw_text="US", context=None, domains=None, inner=_inner)
        assert call_count == 1


def _make_mock_resolver(
    results_by_pair: dict[tuple[str, str | None], ResolutionResult] | None = None,
) -> Any:
    """Build a minimal mock resolver that records distinct typed rows."""
    resolver = MagicMock()
    resolver._runner.available_packs = frozenset()
    resolver._resolve_flow.budget.return_value = None
    call_log: list[tuple[str, ResolutionContext | None]] = []

    def resolve_row(text, *, context=None, **options):
        call_log.append((text, context))
        if results_by_pair is None:
            return _resolved()
        country = context.country if context is not None else None
        return results_by_pair.get((text, country), _no_match())

    resolver._resolve_flow.resolve_row = resolve_row
    resolver._call_log = call_log
    return resolver


class TestBulkDispatchPerRowContext:
    def test_scalar_context_broadcasts(self) -> None:
        from resolvekit._core.api.bulk import _bulk_dispatch

        resolver = _make_mock_resolver()
        ctx_fr = ResolutionContext(country="FR")

        result = _bulk_dispatch(
            resolver=resolver,
            values=["Paris", "Lyon"],
            to=None,
            domain=None,
            context=ctx_fr,
            from_system=None,
            on_no_match="null",
            on_error="null",
            on_ambiguous="null",
        )
        # Scalar context takes the uniform path, with no per-row expansion.
        assert len(result.values) == 2

    def test_per_row_list_context_disambiguates(self) -> None:
        from resolvekit._core.api.bulk import _bulk_dispatch

        results_by_pair = {
            ("Paris", "FR"): _resolved("city/PAR_FR"),
            ("Paris", "US"): _resolved("city/PAR_TX"),
        }
        resolver = _make_mock_resolver(results_by_pair)

        result = _bulk_dispatch(
            resolver=resolver,
            values=["Paris", "Paris"],
            to=None,
            domain=None,
            context={"country": pd.Series(["FR", "US"], dtype=object)},
            from_system=None,
            on_no_match="null",
            on_error="null",
            on_ambiguous="null",
        )
        values = result.values
        assert values[0].entity_id == "city/PAR_FR"
        assert values[1].entity_id == "city/PAR_TX"

    def test_per_row_context_deduplicates_resolve_calls(self) -> None:
        """N rows with K unique (text, context) pairs make at most K resolve calls."""
        from resolvekit._core.api.bulk import _bulk_dispatch

        resolver = _make_mock_resolver()
        # 4 rows, only 2 unique (text, country) pairs.
        _bulk_dispatch(
            resolver=resolver,
            values=["Paris", "Paris", "Paris", "Paris"],
            to=None,
            domain=None,
            context={"country": pd.Series(["FR", "US", "FR", "US"], dtype=object)},
            from_system=None,
            on_no_match="null",
            on_error="null",
            on_ambiguous="null",
        )
        assert [(text, context.country) for text, context in resolver._call_log] == [
            ("Paris", "FR"),
            ("Paris", "US"),
        ]

    def test_per_row_context_length_mismatch_raises(self) -> None:
        from resolvekit._core.api.bulk import _bulk_dispatch

        resolver = _make_mock_resolver()
        with pytest.raises(ValueError, match="context\\['country'\\] length"):
            _bulk_dispatch(
                resolver=resolver,
                values=["Paris", "Lyon", "Berlin"],
                to=None,
                domain=None,
                context={
                    "country": pd.Series(["FR", "DE"], dtype=object)
                },  # length 2 != 3
                from_system=None,
                on_no_match="null",
                on_error="null",
                on_ambiguous="null",
            )

    def test_mixed_scalar_and_per_row_context(self) -> None:
        from resolvekit._core.api.bulk import _bulk_dispatch

        resolver = _make_mock_resolver()
        result = _bulk_dispatch(
            resolver=resolver,
            values=["Paris", "Lyon"],
            to=None,
            domain=None,
            context={
                "country": pd.Series(["FR", "FR"]),
                "entity_types": frozenset({"geo.city"}),  # scalar broadcast
            },
            from_system=None,
            on_no_match="null",
            on_error="null",
            on_ambiguous="null",
        )
        assert len(result.values) == 2
        for _, ctx in resolver._call_log:
            assert ctx.country == "FR"
            assert ctx.entity_types == frozenset({"geo.city"})

    def test_scalar_set_value_does_not_crash_dedup_signature(self) -> None:
        """Scalar set broadcast values (e.g. entity_types) get a typed deduplication key."""
        from resolvekit._core.api.bulk import _bulk_dispatch

        resolver = _make_mock_resolver()
        result = _bulk_dispatch(
            resolver=resolver,
            values=["Paris", "Paris"],
            to=None,
            domain=None,
            context={
                "country": pd.Series(["FR", "US"]),
                "entity_types": {"geo.city"},
            },
            from_system=None,
            on_no_match="null",
            on_error="null",
            on_ambiguous="null",
        )
        assert len(result.values) == 2

    def test_scalar_dict_attributes_does_not_crash_dedup_signature(self) -> None:
        """Scalar dict broadcast values (e.g. attributes) get a typed deduplication key."""
        from resolvekit._core.api.bulk import _bulk_dispatch

        resolver = _make_mock_resolver()
        result = _bulk_dispatch(
            resolver=resolver,
            values=["Paris", "Lyon"],
            to=None,
            domain=None,
            context={
                "country": pd.Series(["FR", "FR"]),
                "attributes": {"geo_level": "city"},
            },
            from_system=None,
            on_no_match="null",
            on_error="null",
            on_ambiguous="null",
        )
        assert len(result.values) == 2

    def test_empty_per_row_context_allowed(self) -> None:
        from resolvekit._core.api.bulk import _bulk_dispatch

        resolver = _make_mock_resolver()
        result = _bulk_dispatch(
            resolver=resolver,
            values=[],
            to=None,
            domain=None,
            context={"country": pd.Series([], dtype=object)},
            from_system=None,
            on_no_match="null",
            on_error="null",
            on_ambiguous="null",
        )
        assert list(result.values) == []


@pytest.fixture(scope="module")
def countries() -> Iterator[Resolver]:
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        yield resolver


class TestPandasAccessorPerRowContext:
    def test_resolve_applies_labels_in_each_row(self, countries: Resolver) -> None:
        import resolvekit.pandas  # noqa: F401

        with override(countries):
            values = pd.Series(["France", "France"], index=[11, 12])
            hints = pd.Series([["geo.country"], ["geo.city"]], index=values.index)
            result = values.resolvekit.resolve(context={"entity_types": hints})

        assert result.values.index.equals(values.index)
        assert [row.entity_id for row in result.source] == ["country/FRA", None]

    def test_resolve_broadcasts_scalar_context(self, countries: Resolver) -> None:
        import resolvekit.pandas  # noqa: F401

        with override(countries):
            values = pd.Series(["France", "Italy"])
            ctx = ResolutionContext(entity_types={"geo.city"})
            found = values.resolvekit.resolve(
                to="iso3", context=ctx, on_no_match="null"
            )
            assert found.isna().all()


def test_a_context_column_with_another_index_is_refused(countries: Resolver) -> None:
    values = pd.Series(["France", "France"])
    kinds = pd.Series([["geo.country"], ["geo.city"]])
    turned = kinds[::-1]

    def codes(kinds: Any) -> list[Any]:
        found = countries.bulk(
            values, to="iso3", context={"entity_types": kinds}, on_no_match="null"
        )
        return [None if pd.isna(code) else code for code in found]

    with pytest.raises(ValueError, match="entity_types"):
        codes(turned)
    assert codes(kinds) == ["FRA", None]
    assert codes(turned.to_numpy()) == [None, "FRA"]
    assert codes(turned.sort_index()) == ["FRA", None]


@pytest.mark.parametrize("blank", ["", "  "])
def test_a_blank_context_cell_is_no_context(countries: Resolver, blank: Any) -> None:
    values = pd.Series(["France", "France", "Kenya"])
    for column in (
        pd.Series([blank, "FR", "Kenya"], dtype=object),
        pl.Series([blank, "FR", "Kenya"]),
    ):
        found = countries.bulk(values, to="iso3", context={"country": column})
        assert found.tolist() == ["FRA", "FRA", "KEN"]
    types = {"entity_types": pd.Series([blank, ["geo.country"], ["geo.country"]])}
    assert countries.bulk(values, to="iso3", context=types).notna().all()


def test_a_context_cell_that_names_no_country_is_an_error_of_its_row(
    countries: Resolver,
) -> None:
    values = pd.Series(["France", "France", "Kenya"])
    context = {"country": pd.Series(["FR", "Multilateral", "KE"])}
    with pytest.raises(ValueError, match=r"position 1 .*'Multilateral'"):
        countries.bulk(values, to="iso3", context=context)
    found = countries.bulk(values, to="iso3", context=context, on_error="null")
    assert found.isna().tolist() == [False, True, False]
    for blank in (None, "", "  "):
        values[1] = blank
        found = countries.bulk(values, to="iso3", context=context)
        assert found.isna().tolist() == [False, True, False]


class TestPolarsAccessorPerRowContext:
    def test_resolve_broadcasts_scalar_context(self, countries: Resolver) -> None:
        pl = pytest.importorskip("polars")
        import resolvekit.polars  # noqa: F401

        with override(countries):
            ctx = ResolutionContext(entity_types={"geo.city"})
            expr = pl.col("name").resolvekit.resolve(
                to="iso3", context=ctx, on_no_match="null"
            )
        frame = pl.DataFrame({"name": ["France", "Italy"]})
        assert frame.with_columns(expr)["name"].to_list() == [None, None]

    def test_resolve_applies_context_expression_per_row(
        self, countries: Resolver
    ) -> None:
        pl = pytest.importorskip("polars")
        import resolvekit.polars  # noqa: F401

        frame = pl.DataFrame(
            {"name": ["France", "France"], "kind": [["geo.country"], ["geo.city"]]}
        )
        with override(countries):
            expr = pl.col("name").resolvekit.resolve(
                to="iso3", context={"entity_types": pl.col("kind")}, on_no_match="null"
            )
        assert frame.with_columns(expr)["name"].to_list() == ["FRA", None]
