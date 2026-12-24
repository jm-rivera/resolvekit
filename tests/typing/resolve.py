"""Static assertions exercised by the project's ty check."""

from fractions import Fraction
from typing import Literal, assert_type

import resolvekit as rk
from resolvekit import EntityRecord, ResolutionResult, Resolver, resolve


def check_direct(
    resolver: Resolver,
    text: str | None,
    target: str,
    optional_target: Literal["iso3"] | None,
    raw: bool,
) -> None:
    assert_type(resolver.resolve("USA", to=None), ResolutionResult)
    assert_type(resolver.resolve("USA", as_result=True, to=None), ResolutionResult)
    assert_type(resolver.resolve(None, to="iso3"), ResolutionResult)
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
    assert_type(
        resolver.resolve(text, to="aliases"), ResolutionResult | list[str] | None
    )
    assert_type(
        resolver.resolve(text, to=optional_target),
        ResolutionResult | str | None,
    )
    assert_type(resolver.resolve("USA", as_result=raw), ResolutionResult | str | None)
    assert_type(resolver.resolve("USA", to=...), ResolutionResult | str | None)
    assert_type(resolver.resolve("USA", to=..., as_result=True), ResolutionResult)
    assert_type(resolver.resolve(None, to=...), ResolutionResult)


def check_facade(target: str) -> None:
    assert_type(rk.resolve("USA", as_result=True), ResolutionResult)
    assert_type(rk.resolve("USA", to=None), ResolutionResult)
    assert_type(rk.resolve(None, to="iso3"), ResolutionResult)
    assert_type(rk.resolve(840.0, to="iso3", from_system="iso_numeric"), str | None)
    assert_type(resolve(text="USA", to="aliases"), list[str] | None)
    assert_type(resolve("USA", to=EntityRecord), EntityRecord | None)
    assert_type(resolve("USA", to="m49"), str | None)
    assert_type(resolve("USA", to=["iso3", "name"]), str | None)
    assert_type(
        resolve("USA", to=target),
        str | int | float | bool | list[str] | None,
    )
    assert_type(resolve("USA"), ResolutionResult | str | None)
    assert_type(resolve("USA", to=...), ResolutionResult | str | None)
    assert_type(resolve("USA", to=..., as_result=True), ResolutionResult)
    assert_type(resolve(None, to=...), ResolutionResult)


def check_view(resolver: Resolver, raw: bool) -> None:
    view = resolver.to("aliases")
    assert_type(view.resolve("USA"), str | None)
    assert_type(view.resolve(None, as_result=False), str | None)
    assert_type(view.resolve("USA", as_result=True), ResolutionResult)
    assert_type(view.resolve("USA", as_result=raw), ResolutionResult | str | None)
    assert_type(view.snap(query="USA", candidates=["country/USA"]), str | None)
