"""Recipient names as Biennial Transparency Reports write them."""

from collections.abc import Iterator

import pytest

from resolvekit import Resolver


@pytest.fixture(scope="module")
def auto() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("MALI REP", "country/MLI"),
        ("Mali Rep", "country/MLI"),
        ("Mali Rep.", "country/MLI"),
        ("Jordan rep", "country/JOR"),
        ("NIGER REP", "country/NER"),
        ("Rep. of Moldova", "country/MDA"),
        ("KOREA REP", "country/KOR"),
        ("CONGO (DEMOCRATIC REP.)", "country/COD"),
        ("Latin America & Caribbean Regional", "geo.region/oecd:498"),
        ("Solomon Isds", "country/SLB"),
        ("Br. Virgin Isds", "country/VGB"),
        ("Micronesia (Fed. States of)", "country/FSM"),
        ("FS Micronesia", "country/FSM"),
        ("IR Iran", "country/IRN"),
        ("N. Ireland", "undata-geo/G00002230"),
        ("N. Mariana Isds", "country/MNP"),
        ("Papua N. Guinea", "country/PNG"),
    ],
)
def test_recipient_string_resolves(auto: Resolver, text: str, expected: str) -> None:
    assert auto.resolve_id(text) == expected


@pytest.mark.parametrize(
    "text", ["CONGO REP", "Congo Rep", "CONGO, REP.", "CONGO REP."]
)
def test_congo_rep_is_not_the_democratic_republic(auto: Resolver, text: str) -> None:
    result = auto.resolve(text)
    assert result.entity_id == "country/COG"


@pytest.mark.parametrize(
    "text",
    [
        "sales rep",
        "SALES REP",
        "union rep",
        "UNION REP",
        "Rep Office",
        "HR REP",
        "state rep",
        "Repton",
        "report",
    ],
)
def test_other_uses_of_rep_match_nothing(auto: Resolver, text: str) -> None:
    assert auto.resolve_id(text) is None


@pytest.mark.parametrize("text", ["Île-de-France", "Ile de France"])
def test_a_region_of_france_is_not_mauritius(auto: Resolver, text: str) -> None:
    assert auto.resolve_id(text) is None


def test_na_stays_unmatched(auto: Resolver) -> None:
    assert auto.resolve_id("NA") is None
    assert list(
        auto.bulk(values=["NA", "MALI REP"], to="iso3", on_no_match="null")
    ) == [None, "MLI"]
    assert not auto.parse("NA").entities


@pytest.mark.parametrize("text", ["CONGO (DEMOCRATIC REP.)", "Grants to %s in 2022"])
def test_parse_links_the_whole_congo_name(auto: Resolver, text: str) -> None:
    name = "CONGO (DEMOCRATIC REP.)"
    text = text.replace("%s", name)
    (entity,) = auto.parse(text).entities
    assert entity.surface == name
    assert text[entity.start : entity.end] == name
    assert entity.entity_id == "country/COD"


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("Africa", "298"),
        ("Asia", "798"),
        ("Europe", "89"),
        ("Oceania", "889"),
        ("South America", "489"),
    ],
)
def test_continent_has_the_code_of_its_regional_recipient(
    auto: Resolver, name: str, code: str
) -> None:
    continent = auto.resolve_id(name)
    assert continent is not None and continent.startswith("wikidataId/")
    assert auto.resolve(name, to="oecd:recipient") == code
    # The code itself still names the OECD recipient.
    region = auto.resolve_id(code, from_system="oecd:recipient")
    assert region == f"geo.region/oecd:{code}"


def test_bare_recipient_codes_find_nothing(auto: Resolver) -> None:
    # 498 is also Moldova's ISO number.
    assert [auto.resolve_id(code) for code in ("298", "498")] == [None, None]
