"""Spelling correction never leads to an abbreviation."""

from collections.abc import Iterator

import pytest

from resolvekit import Resolver
from resolvekit.core.model import MatchTier, ReasonCode
from resolvekit.shared.sources.symspell_base import corrects_to_abbreviation

USAID = "org/oecd:agency:USA:1"


@pytest.fixture(scope="module")
def resolver() -> Iterator[Resolver]:
    with Resolver.auto() as resolver:
        yield resolver


@pytest.mark.parametrize(
    "query",
    [
        "USAID",
        "usaid",
        "U.S. Agency for International Development",
        "United States Agency for International Development",
    ],
)
def test_usaid_resolves_to_the_agency(resolver: Resolver, query: str) -> None:
    assert resolver.resolve(query, as_result=True).entity_id == USAID


@pytest.mark.parametrize("query", ["USAID", "usaid"])
def test_usaid_is_an_exact_name(resolver: Resolver, query: str) -> None:
    result = resolver.resolve(query, as_result=True, min_tier="exact")
    assert result.match_tier == MatchTier.EXACT_NAME


@pytest.mark.parametrize(
    "query",
    # Each is close to "usa", "us", "u.s.", "eua", "ukr", "prc", "the usa" or an agency.
    [
        "USAF",
        "USPS",
        "UNSC",
        "EUAA",
        "UKRI",
        "PRCS",
        "the USAF",
        "UKAID",
        "ausaid",
        "UK aid",
        "USDA",
        "FEMA",
        "INAFI",
    ],
)
def test_an_acronym_is_not_a_misspelt_abbreviation(
    resolver: Resolver, query: str
) -> None:
    assert resolver.resolve(query, as_result=True).entity_id is None


@pytest.mark.parametrize("query", ["Munich", "Tokyo", "Miami"])
def test_a_short_word_is_not_two_edits_from_a_country(
    resolver: Resolver, query: str
) -> None:
    result = resolver.resolve(query, as_result=True)
    assert not (result.entity_id or "").startswith("country/")


def test_usaid_is_not_a_country_without_organizations() -> None:
    with Resolver.auto(domains=["geo"]) as geo:
        assert geo.resolve("USAID", as_result=True).entity_id is None


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Mexco", "country/MEX"),
        ("Swed", "country/SWE"),
        ("Ugan", "country/UGA"),
        ("Taiw", "country/TWN"),
        ("Grmny", "country/DEU"),
        ("Brzl", "country/BRA"),
        ("teh USA", "country/USA"),
        ("th UK", "country/GBR"),
        ("Valoe", "figi/BBG001S69SH4"),
        ("U.S.A", "country/USA"),
        ("theU.K.", "country/GBR"),
        ("U.A.E", "country/ARE"),
    ],
)
def test_misspelt_names_still_resolve(
    resolver: Resolver, query: str, expected: str
) -> None:
    assert resolver.resolve(query, as_result=True).entity_id == expected


@pytest.mark.parametrize(
    ("query", "expected"), [("USSA", "country/USA"), ("UAEE", "country/ARE")]
)
def test_one_edit_in_four_letters_is_accepted_only_by_snap(
    resolver: Resolver, query: str, expected: str
) -> None:
    candidates = ["country/USA", "country/ARE", "country/FRA"]
    assert resolver.snap(query=query, candidates=candidates) == expected
    result = resolver.resolve(
        query, as_result=True, context={"entity_types": ["geo.country"]}
    )
    assert result.entity_id is None
    assert result.reasons == (ReasonCode.WEAK_SPELLING_CORRECTION,)
    assert result.candidates[0].entity_id == expected


def test_usaid_is_not_a_country_among_given_countries(resolver: Resolver) -> None:
    result = resolver.resolve(
        "USAID", as_result=True, context={"entity_types": ["geo.country"]}
    )
    assert result.entity_id is None


@pytest.mark.parametrize(
    ("text", "corrected", "expected"),
    [
        ("usaid", "usa", True),
        ("the usaf", "the usa", True),
        ("unsc", "u.s.", True),
        ("u.s.a", "u.s.a.", False),
        ("teh usa", "the usa", False),
        ("chda", "chad", False),
        # Qatar in Arabic and Japan in Kanji are whole names.
        ("\u0642\u0637\u0631\u0631", "\u0642\u0637\u0631", False),
        ("\u65e5\u672c\u56fd", "\u65e5\u672c", False),
    ],
)
def test_corrects_to_abbreviation(text: str, corrected: str, expected: bool) -> None:
    assert corrects_to_abbreviation(text, corrected) is expected
