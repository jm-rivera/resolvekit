"""Hyphenated place names versus ISO 3166-2 subdivision codes."""

from collections.abc import Iterator

import pytest

from resolvekit import Resolver

_ROWS = [
    {"id": "hanoi", "name": "Ha Noi", "entity_type": "geo.city", "iso": None},
    {"id": "kut", "name": "Al Kut", "entity_type": "geo.city", "iso": None},
    {"id": "ca", "name": "California", "entity_type": "geo.admin1", "iso": "US-CA"},
    {"id": "eng", "name": "England", "entity_type": "geo.admin1", "iso": "GB-ENG"},
    {"id": "gu", "name": "Guam", "entity_type": "geo.admin1", "iso": "US-GU"},
]


@pytest.fixture(scope="module")
def resolver() -> Iterator[Resolver]:
    with Resolver.from_records(
        _ROWS,
        domain="geo",
        name="name",
        id="id",
        entity_type="entity_type",
        codes={"iso3166_2": "iso"},
    ) as built:
        yield built


@pytest.mark.parametrize(
    ("query", "entity_id"),
    [
        ("Ha-Noi", "geo/hanoi"),
        ("ha-noi", "geo/hanoi"),
        ("Al-Kut", "geo/kut"),
    ],
)
def test_hyphenated_name_resolves_like_spaced_name(
    resolver: Resolver, query: str, entity_id: str
) -> None:
    assert resolver.resolve(query.replace("-", " "), as_result=True).entity_id == (
        entity_id
    )
    assert resolver.resolve(query, as_result=True).entity_id == entity_id


@pytest.mark.parametrize(
    ("query", "entity_id"),
    [("US-CA", "geo/ca"), ("GB-ENG", "geo/eng"), ("us-gu", "geo/gu")],
)
def test_subdivision_code_resolves_as_code(
    resolver: Resolver, query: str, entity_id: str
) -> None:
    result = resolver.resolve(query, as_result=True)
    assert result.entity_id == entity_id
    assert result.match_tier is not None
    assert result.match_tier.value == "exact_code"


@pytest.mark.parametrize("query", ["us-ca", "US-CA"])
def test_unknown_subdivision_code_matches_no_country(query: str) -> None:
    with Resolver.from_modules(module_ids=["geo.countries"]) as countries:
        assert countries.resolve(query, as_result=True).entity_id is None
