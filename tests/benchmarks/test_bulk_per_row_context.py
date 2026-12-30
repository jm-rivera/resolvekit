"""Count row resolutions through the public bulk path."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any

import pandas as pd
import pytest

from resolvekit import Resolver
from resolvekit._core.model import ResolutionContext, ResolutionResult, ResolutionStatus


@pytest.fixture
def resolver() -> Iterator[Resolver]:
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as instance:
        yield instance


@pytest.mark.parametrize(
    ("pairs", "repeats"),
    [
        ([("Paris", country) for country in ("FR", "DE", "GB", "US", "IT")], 10),
        ([(f"City{i}", "FR") for i in range(10)], 1),
        ([("Paris", "fr"), ("Paris", "FR")], 1),
        ([("Paris", "FR"), ("Berlin", "DE"), ("Paris", "DE"), ("Berlin", "FR")], 250),
    ],
    ids=["five-repeated", "all-unique", "equivalent-contexts", "four-repeated"],
)
def test_bulk_resolves_each_typed_pair_once(
    resolver: Resolver,
    monkeypatch: pytest.MonkeyPatch,
    pairs: list[tuple[str, str]],
    repeats: int,
) -> None:
    calls: list[tuple[str, str]] = []

    def resolve_row(
        text: str, *, context: ResolutionContext, **options: Any
    ) -> ResolutionResult:
        assert context.country is not None
        calls.append((text, context.country))
        return ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id=f"{text}/{context.country}",
        )

    monkeypatch.setattr(resolver._resolve_flow, "resolve_row", resolve_row)
    values, countries = zip(*(pairs * repeats), strict=True)
    typed_pairs = [(text, country.upper()) for text, country in pairs]
    expected_ids = [f"{text}/{country}" for text, country in typed_pairs * repeats]

    result = resolver.bulk(
        values=values,
        context={"country": pd.Series(countries)},
        on_error="raise",
    )

    assert calls == list(dict.fromkeys(typed_pairs))
    assert [row.entity_id for row in result.values] == expected_ids
    assert [row.entity_id for row in result.source] == expected_ids


def test_bulk_mixed_context_retains_types_and_canonical_deduplication(
    resolver: Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    contexts = []

    def resolve_row(
        text: str, *, context: ResolutionContext, **options: Any
    ) -> ResolutionResult:
        contexts.append(context)
        return ResolutionResult(
            status=ResolutionStatus.RESOLVED, entity_id="country/FRA"
        )

    monkeypatch.setattr(resolver._resolve_flow, "resolve_row", resolve_row)
    results = resolver.bulk(
        values=["France"] * 6,
        context={
            "attributes": pd.Series([{"level": 1}, {"level": True}, {"level": 1}] * 2),
            "as_of": pd.Series([date(2020, 1, 31)] * 3 + ["2020-01-31"] * 3),
            "country": "FR",
        },
    )
    assert [context.attributes["level"] for context in contexts] == [1, True]
    assert type(contexts[1].attributes["level"]) is bool
    first, second = results.source[:2]
    assert first is not second
    assert all(row is first for row in results.source[::3] + results.source[2::3])
    assert results.source[4] is second


def test_fixed_attributes_are_captured_once_per_bulk_call(
    resolver: Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    attributes = {"scope": "before"}
    captured = []

    def resolve_row(
        text: str, *, context: ResolutionContext, **options: Any
    ) -> ResolutionResult:
        captured.append(context.attributes["scope"])
        attributes["scope"] = "after"
        return ResolutionResult(
            status=ResolutionStatus.RESOLVED, entity_id="country/FRA"
        )

    monkeypatch.setattr(resolver._resolve_flow, "resolve_row", resolve_row)
    resolver.bulk(
        values=["France"] * 3,
        context={
            "country": pd.Series(["FR", "FR", "ES"]),
            "attributes": attributes,
        },
        on_error="raise",
    )
    assert captured == ["before", "before"]
