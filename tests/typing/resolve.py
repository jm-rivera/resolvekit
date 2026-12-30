"""Static assertions exercised by the project's ty check."""

from datetime import date
from fractions import Fraction
from typing import Literal, assert_type

import resolvekit as rk
from resolvekit import (
    EntityRecord,
    ResolutionContext,
    ResolutionResult,
    Resolver,
    resolve,
)
from resolvekit.types import BulkResult, SuggestionResult


def check_direct(
    resolver: Resolver,
    text: str | None,
    target: str,
    optional_target: Literal["iso3"] | None,
) -> None:
    assert_type(resolver.resolve("USA", to=None), ResolutionResult)
    assert_type(resolver.resolve("USA"), ResolutionResult)
    assert_type(resolver.resolve(None), ResolutionResult)
    assert_type(resolver.resolve(None, to="iso3"), str | None)
    assert_type(resolver.resolve(None, to=["iso3", "name"]), str | None)
    assert_type(resolver.resolve("USA", to="iso3"), str | None)
    assert_type(resolver.resolve("USA", to="dcid"), str | None)
    assert_type(
        resolver.resolve(
            "USA", to="iso3", min_tier="exact", prefer_types=["geo.country"]
        ),
        str | None,
    )
    assert_type(resolver.resolve("USA", to="oecd:dotstat"), str | None)
    assert_type(resolver.resolve(Fraction(840), to="iso3"), str | None)
    assert_type(resolver.resolve("USA", to="aliases"), list[str] | None)
    assert_type(resolver.resolve("USA", to=["iso3", "name"]), str | None)
    assert_type(resolver.resolve("USA", to=EntityRecord), EntityRecord | None)
    assert_type(
        resolver.resolve("USA", to=target),
        str | int | float | bool | list[str] | None,
    )
    assert_type(resolver.resolve(text, to="aliases"), list[str] | None)
    assert_type(
        resolver.resolve(text, to=optional_target),
        ResolutionResult | str | None,
    )


def check_snap(resolver: Resolver, target: str) -> None:
    names = ["Tanzania", "Kenya"]
    assert_type(resolver.snap(query="Kenia", candidates=names), str | None)
    assert_type(resolver.snap(query="Kenia", candidates=names, to="iso3"), str | None)
    assert_type(
        resolver.snap(query="Kenia", candidates=names, to=["iso3", "name"]), str | None
    )
    assert_type(
        resolver.snap(query="Kenia", candidates=names, to=EntityRecord),
        EntityRecord | None,
    )
    assert_type(
        resolver.snap(query="Kenia", candidates=names, to=target),
        str | int | float | bool | list[str] | None,
    )
    assert_type(rk.snap(query="Kenia", candidates=names), str | None)


def check_columns(resolver: Resolver) -> None:
    assert_type(resolver.bulk(["USA"]), BulkResult)
    assert_type(rk.bulk(["USA"]), BulkResult)
    assert_type(resolver.suggest("uni"), list[SuggestionResult])
    assert_type(rk.suggest("uni"), list[SuggestionResult])


def check_facade(target: str) -> None:
    assert_type(rk.resolve("USA", to=None), ResolutionResult)
    assert_type(rk.resolve(None, to="iso3"), str | None)
    assert_type(rk.resolve(840.0, to="iso3", from_system="iso_numeric"), str | None)
    assert_type(resolve(text="USA", to="aliases"), list[str] | None)
    assert_type(resolve("USA", to=EntityRecord), EntityRecord | None)
    assert_type(resolve("USA", to="m49"), str | None)
    assert_type(resolve("USA", to=["iso3", "name"]), str | None)
    assert_type(
        resolve("USA", to=target),
        str | int | float | bool | list[str] | None,
    )
    assert_type(resolve("USA"), ResolutionResult)


def check_context() -> None:
    context = ResolutionContext(
        as_of="2020-01-01",
        entity_types={"geo.country"},
        attributes={"level": ["primary", "secondary"]},
    )
    assert_type(context.as_of, date | None)
    assert_type(context.entity_types, frozenset[str] | None)


def check_lists(resolver: Resolver, target: str) -> None:
    for method in (resolver.within, resolver.related):
        assert_type(method("Africa"), list[EntityRecord])
        assert_type(method("Africa", to="iso3"), list[str | None])
        assert_type(method("Africa", to=target), list[str | int | float | bool | None])


def check_view(resolver: Resolver) -> None:
    view = resolver.to("aliases")
    assert_type(view.resolve("USA"), str | None)
    assert_type(view.resolve(None), str | None)
    assert_type(view.snap(query="USA", candidates=["country/USA"]), str | None)
