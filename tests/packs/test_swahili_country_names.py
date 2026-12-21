"""Swahili country names in the bundled geo.countries pack."""

from __future__ import annotations

import pytest

from resolvekit import Resolver


@pytest.fixture(scope="module")
def countries() -> Resolver:
    return Resolver.from_modules(module_ids=["geo.countries"])


@pytest.mark.parametrize(
    ("name", "iso3"),
    [("Ujerumani", "DEU"), ("Uholanzi", "NLD"), ("Visiwa vya Marshall", "MHL")],
)
def test_swahili_name_resolves_and_round_trips(
    countries: Resolver, name: str, iso3: str
) -> None:
    assert countries.resolve(name, to="iso3") == iso3
    assert countries.resolve(iso3, to="name:sw") == name
