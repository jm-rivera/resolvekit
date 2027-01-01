"""Spelling correction never leads to an abbreviation."""

from collections.abc import Iterator

import pytest

from resolvekit import Resolver
from resolvekit._core.model import MatchTier, ReasonCode
from resolvekit._shared.sources.symspell_base import corrects_to_abbreviation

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
    assert resolver.resolve(query).entity_id == USAID


@pytest.mark.parametrize("query", ["USAID", "usaid"])
def test_usaid_is_an_exact_name(resolver: Resolver, query: str) -> None:
    result = resolver.resolve(query, min_tier="exact")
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
        "FEMA",
        "INAFI",
        "UN DPO",
        "Nora D",
        # A word in Portuguese, without its accent.
        "comeca",
        # Serbia in Dutch, and one letter from an agency of Peru.
        "Servi\u00eb",
    ],
)
def test_an_acronym_is_not_a_misspelt_abbreviation(
    resolver: Resolver, query: str
) -> None:
    assert resolver.resolve(query).entity_id is None


@pytest.mark.parametrize("query", ["Munich", "Tokyo", "Miami"])
def test_a_short_word_is_not_two_edits_from_a_country(
    resolver: Resolver, query: str
) -> None:
    result = resolver.resolve(query)
    assert not (result.entity_id or "").startswith("country/")


def test_usaid_is_not_a_country_without_organizations() -> None:
    with Resolver.auto(domains=["geo"]) as geo:
        assert geo.resolve("USAID").entity_id is None


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Mexco", "country/MEX"),
        # A space or an accent more or less leaves the acronym as it is.
        ("DGGF1", "org/oecd:agency:NLD:15"),
        ("C\u00c9DEAO", "undata-geo/G00500250"),
        ("Europ\u00e9an Unin", "EuropeanUnion"),
        ("teh USA", "country/USA"),
        ("Valoe", "figi/BBG001S69SH4"),
        ("U.S.A", "country/USA"),
        ("theU.K.", "country/GBR"),
        ("U.A.E", "country/ARE"),
        ("St Kitts y Nevis", "country/KNA"),
        ("Bosnia i Hercegovina", "country/BIH"),
        # "And" in a language that the packs do not have.
        ("Bosnia dan Herzegovina", "country/BIH"),
        ("Trinidad og Tobago", "country/TTO"),
        ("Antigua a Barbuda", "country/ATG"),
        ("Trinidad e Tobago", "country/TTO"),
        ("BOSNIA E HERZEGOVINA", "country/BIH"),
        # str.title() writes "y" as a capital.
        ("Sao Tome Y Principe", "country/STP"),
        ("Turks Y Caicos Islands", "country/TCA"),
        ("Svalbard ja Jan Mayen", "country/SJM"),
        ("S. Kitts and Navis", "country/KNA"),
        ("S Vincent and the Grenadins", "country/VCT"),
    ],
)
def test_misspelt_names_still_resolve(
    resolver: Resolver, query: str, expected: str
) -> None:
    assert resolver.resolve(query).entity_id == expected


def test_a_capital_letter_is_a_label_and_not_a_foreign_and() -> None:
    names = ["Vitamin and Mineral Fund", "Hepatitis and Liver Centre"]
    names += ["Ward and Block Clinic", "Block and Tackle"]
    queries = ["Vitamin D Mineral Fund", "Vitamin E Mineral Fund", "Block A Tackle"]
    queries += ["Hepatitis A Liver Centre", "Ward D Block Clinic"]
    queries += ["VITAMIN D MINERAL FUND", "BLOCK A TACKLE"]
    rows = [{"name": name} for name in names]
    with Resolver.from_records(rows, name="name", warm=False, cache=False) as own:
        assert [own.resolve(query).entity_id for query in queries] == [None] * len(
            queries
        )
        assert [result.entity_id for result in own.bulk(queries)] == [None] * len(
            queries
        )
        found = [own.snap(query=query, candidates=names) for query in queries]
        assert found == [None] * len(queries)
        assert own.resolve("Vitamin e Mineral Fund").is_resolved


@pytest.mark.parametrize(
    ("query", "expected"), [("USSA", "country/USA"), ("UAEE", "country/ARE")]
)
def test_one_edit_in_four_letters_is_not_accepted(
    resolver: Resolver, query: str, expected: str
) -> None:
    candidates = ["country/USA", "country/ARE", "country/FRA"]
    assert resolver.snap(query=query, candidates=candidates) is None
    loose = resolver.snap(query=query, candidates=candidates, max_distance=0.6)
    assert loose == expected
    result = resolver.resolve(query, context={"entity_types": ["geo.country"]})
    assert result.entity_id is None
    assert result.reasons == (ReasonCode.WEAK_SPELLING_CORRECTION,)
    assert result.candidates[0].entity_id == expected


def test_usaid_is_not_a_country_among_given_countries(resolver: Resolver) -> None:
    result = resolver.resolve("USAID", context={"entity_types": ["geo.country"]})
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


@pytest.mark.parametrize("context", [None, {"entity_types": ["geo.city"]}])
def test_a_correction_keeps_the_region_after_a_comma(
    context: dict[str, list[str]] | None,
) -> None:
    places = [
        {"id": "1", "name": "Cambridge", "full": "Cambridge, MA"},
        {"id": "2", "name": "Uxbridge", "full": "Uxbridge, ON"},
    ]
    with Resolver.from_records(
        places,
        domain="geo",
        id="id",
        name="name",
        aliases="full",
        entity_type="geo.city",
    ) as own:
        found = {
            text: own.resolve(text, context=context).entity_id
            for text in (
                "Cambridge, MA",
                "Cambrigde, MA",
                "Cambrigde MA",
                "Cambridge, MD",
                "Uxbridge, OK",
            )
        }
    assert found["Cambridge, MA"] is not None
    assert found["Cambrigde, MA"] == found["Cambrigde MA"] == found["Cambridge, MA"]
    assert found["Cambridge, MD"] is found["Uxbridge, OK"] is None
