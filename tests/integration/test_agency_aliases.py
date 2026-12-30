"""Names of agencies and donors in the bundled data."""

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
        ("Swedish International Development Cooperation Agency", "agency:SWE:1"),
        ("International Organization for Migration", "agency:1022:10"),
        ("OIM", "agency:1022:10"),
        ("United Nations Office for Project Services", "agency:1022:7"),
        ("Gavi, the Vaccine Alliance", "provider:1311"),
        ("African Development Bank Group", "provider:913"),
        ("OFID", "provider:951"),
        ("KfW Development Bank", "agency:DEU:2"),
        ("GTZ", "agency:DEU:52"),
        ("CIRAD", "agency:FRA:46"),
        ("国際協力機構", "agency:JPN:8"),
        ("国連開発計画", "provider:959"),
        ("Land Berlin", "agency:DEU:90"),
        ("Freie und Hansestadt Hamburg", "agency:DEU:81"),
        # The place, an ordinary word, and a spelling correction to one.
        ("Berlin", None),
        ("Hessen", None),
        ("found", None),
        ("bound", None),
        ("local", None),
        # Short forms with more than one meaning.
        ("BAD", None),
        ("PMA", None),
        ("MIN", None),
        # Not a misspelt "BAsD" or "Sida", which are acronyms.
        ("based", None),
        ("Saida", None),
        ("sfida", None),
        # The OECD's list also calls the State Department "STATE".
        ("US state", None),
        ("Afr.DB", "provider:913"),
        ("US State Department", "agency:USA:11"),
        # The acronym with the country or a kind of organization.
        ("JICA (Japan)", "agency:JPN:8"),
        ("USAID, United States", "agency:USA:1"),
    ],
)
def test_names_of_donors(auto: Resolver, text: str, expected: str | None) -> None:
    entity_id = None if expected is None else f"org/oecd:{expected}"
    assert auto.resolve_id(text) == entity_id


@pytest.mark.parametrize(
    ("text", "agencies"),
    [
        # Words of one name side by side, and of the other name apart.
        ("United States International Development", {"USA:1", "USA:34"}),
        ("U.S. International Development", {"USA:1", "USA:34"}),
        ("International Development Cooperation Agency", {"SWE:1", "MEX:1"}),
    ],
)
def test_the_words_of_two_agencies_give_neither(
    auto: Resolver, text: str, agencies: set[str]
) -> None:
    result = auto.resolve(text)
    assert result.entity_id is None
    assert {f"org/oecd:agency:{code}" for code in agencies} <= {
        candidate.entity_id for candidate in result.candidates
    }


@pytest.mark.parametrize("text", ["UNITA", "junta"])
def test_a_word_near_an_acronym_is_not_corrected_to_it(
    auto: Resolver, text: str
) -> None:
    """The Angolan party UNITA is one letter from UNITAR and from UNTA."""
    assert auto.resolve(text, domain="org").entity_id is None


def test_an_agency_of_the_un_system_is_no_part_of_the_pooled_funds(
    auto: Resolver,
) -> None:
    iom = auto.entity("IOM")
    assert iom is not None
    assert (iom.entity_type, iom.relations) == ("org.institution", [])


def test_the_french_name_of_usaid_names_its_country(auto: Resolver) -> None:
    name = "Agence des États-Unis pour le développement international"
    assert auto.resolve("USAID", to="name:fr") == name
    assert auto.resolve_id("Agence de développement international") == (
        "org/oecd:agency:USA:1"
    )


@pytest.mark.parametrize(
    ("code", "language", "name"),
    [
        # Neither the former short names, GTZ and IFU, nor the acronyms.
        (
            "DEU:52",
            "en",
            "Deutsche Gesellschaft für Internationale Zusammenarbeit (GIZ) GmbH",
        ),
        ("DNK:3", "en", "Impact Fund Denmark"),
        ("GBR:2", "en", "British International Investment"),
        ("SWE:1", "en", "Swedish International Development Cooperation Agency"),
        ("1022:10", "en", "International Organization for Migration"),
        ("DEU:2", "de", "Kreditanstalt für Wiederaufbau"),
        ("DEU:89", "fr", "Land de Sarre"),
    ],
)
def test_a_language_gives_the_current_full_name(
    auto: Resolver, code: str, language: str, name: str
) -> None:
    agency = auto.resolve(code, from_system="oecd:agency", to=f"name:{language}")
    assert agency == name


def test_agency_abbreviation_must_match_country_or_parent() -> None:
    with Resolver.from_modules(module_ids=["org.governments"]) as resolver:
        for query, donor, iso2, agency in [
            ("IN", "NOR", "NO", "7"),
            ("DC", "ARE", "AE", "21"),
        ]:
            expected = f"org/oecd:agency:{donor}:{agency}"
            for hint in ({"country": "FR"}, {"parent_ids": ["bogus"]}, {}):
                assert resolver.resolve(query, context=hint).entity_id != expected
            for hint in (
                {"country": iso2},
                {"country": donor},
                {"parent_ids": [f"country/{donor}"]},
            ):
                assert resolver.resolve(query, context=hint).entity_id == expected


def test_explicit_overlay_aliases_are_not_scoped_as_agency_codes() -> None:
    from resolvekit._core.model import MatchTier

    with (
        Resolver.from_modules(module_ids=["org.governments"]) as base,
        base.augment(
            [{"oecd:agency": "NOR:7", "labels": ["ZQ", "987654"]}],
            link_on=["oecd:agency"],
            add_aliases="labels",
            cache=False,
            on_miss="error",
        ) as augmented,
    ):
        for query in ("ZQ", "987654"):
            result = augmented.resolve(query)
            assert result.entity_id == "org/oecd:agency:NOR:7"
            assert result.match_tier == MatchTier.EXACT_NAME
