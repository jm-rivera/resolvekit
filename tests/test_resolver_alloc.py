"""Results refer to the resolver that made them."""

from __future__ import annotations

from unittest.mock import MagicMock

from resolvekit._core.api.resolver import Resolver
from resolvekit._core.model.result import ReasonCode, ResolutionResult, ResolutionStatus


def _make_resolver() -> Resolver:
    runner = MagicMock()
    runner.available_packs = frozenset({"geo"})
    return Resolver(runner=runner, cache_size=0)


def _no_match(query_text: str | None = None) -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        reasons=[ReasonCode.NO_CANDIDATES],
        query_text=query_text,
    )


def test_bulk_sets_resolver_ref_on_each_row() -> None:
    resolver = _make_resolver()
    resolver._runner.resolve.return_value = _no_match()

    rows = [
        row
        for texts in (["US", "DE", "FR"], ["GB", None, "JP"])
        for row in resolver.bulk(values=texts, on_no_match="null").source
    ]

    assert len(rows) == 6
    assert all(row._explainer() is resolver for row in rows)


def test_resolve_sets_resolver_ref_on_result() -> None:
    resolver = _make_resolver()
    resolver._runner.resolve.return_value = _no_match()

    result = resolver.resolve("US")

    assert result._explainer is not None
    assert result._explainer() is resolver


def test_regular_scalar_preserves_narrow_input_override() -> None:
    class NarrowResolver(Resolver):
        def _resolve_input(
            self, text, *, domain, context, from_system, include_entity, timeout
        ):
            return _no_match(text)

    with NarrowResolver(runner=MagicMock(), cache_size=0) as resolver:
        result = resolver.resolve("France")
        assert result == _no_match("France")
