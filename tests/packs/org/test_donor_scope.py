"""A donor country in ``parent_ids`` rules out other donors' agencies."""

from collections.abc import Iterator

import pandas as pd
import pytest

from resolvekit import Resolver
from resolvekit._core.model import MatchTier, ReasonCode, ResolutionStatus
from resolvekit.capabilities import Capability
from resolvekit.errors import ResolvekitWarning

MINISTRY = "Ministry of Industry and Trade"
CZECH_MINISTRY = "org/oecd:agency:CZE:9"
EUROPE = "org/oecd:provider:68"


@pytest.fixture(scope="module")
def auto() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def org() -> Iterator[Resolver]:
    with Resolver.auto(domains=["org"], warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize("recipient", ["KEN", "VNM", "JOR"])
def test_out_of_scope_ministry_does_not_match(auto, org, recipient):
    context = {"parent_ids": [f"country/{recipient}"]}
    for resolver in (auto, org):
        scoped = resolver.resolve(MINISTRY, context=context)
        assert scoped.status is ResolutionStatus.NO_MATCH
        assert scoped.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
    [rule] = scoped.explain().applied_rules
    assert "org_donor_scope_constraint" in rule


def test_in_scope_ministry_still_matches(auto):
    for parents in (["country/CZE"], ["country/KEN", "country/CZE"]):
        assert (
            auto.resolve_id(MINISTRY, context={"parent_ids": parents}) == CZECH_MINISTRY
        )


@pytest.mark.parametrize(
    ("name", "agency", "donor"),
    [
        (MINISTRY, CZECH_MINISTRY, "CZ"),
        # A misspelt name, part of one, and an acronym.
        ("Ministry of Comerce", "org/oecd:agency:THA:5", "THA"),
        ("National Institute of Canc", "org/oecd:agency:BRA:9", "BR"),
        ("SENER", "org/oecd:agency:MEX:7", "MX"),
        # Agencies of several countries have the acronym.
        ("Ministry of Industry and Trade (MIT)", CZECH_MINISTRY, "CZ"),
        ("Department of Agriculture (AGR)", "org/oecd:agency:USA:2", "US"),
        # The data also has a shorter name of the agency, "JUSTICE".
        ("Department of Justice", "org/oecd:agency:USA:15", "US"),
        ("Federal Ministry of Health", "org/oecd:agency:DEU:66", "DE"),
        # "Ministry of Social Security and Labour" names it, and this order does not.
        ("Ministry of Labour and Social Security", "org/oecd:agency:LTU:13", "LT"),
        # The parties are of the United States and Puerto Rico.
        ("Green Party", "politicalParty/GreenParty", "US"),
        ("Labour Party", "politicalParty/LaborParty", "US"),
        ("Popular Democratic Party", "org/fec:party:PPD", "PR"),
    ],
)
def test_a_name_that_many_countries_use_needs_the_country(
    auto, org, name, agency, donor
):
    for resolver in (auto, org):
        for context in (None, {"parent_ids": [EUROPE]}):
            result = resolver.resolve(name, context=context)
            assert result.is_ambiguous
            assert result.reasons == (ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY,)
            assert result.candidates[0].entity_id == agency
            assert resolver.resolve(
                name, context=context, prefer_types="org.government_organization"
            ).is_ambiguous
        assert resolver.resolve_id(name, context={"country": donor}) == agency
        assert not resolver.parse(f"The {name} said so.").entities


def test_another_country_does_not_give_the_agency_of_a_common_name(auto):
    options = {"context": {"country": "KE"}, "on_ambiguous": "best"}
    assert auto.resolve(MINISTRY, context=options["context"]).is_ambiguous
    assert auto.resolve_id(MINISTRY, **options) is None
    with pytest.warns(ResolvekitWarning, match="1 row ambiguous"):
        assert auto.bulk([MINISTRY], to="name", **options) == [None]
    assert auto.resolve("EXIM", context=options["context"]).is_ambiguous
    assert auto.resolve_id("EXIM", **options) is None

    class Rerank(Capability):
        def rerank(self, question):
            return [0.9 if "CZE" in c.entity_id else 0.4 for c in question.candidates]

    with auto.variant(capabilities=[*auto.capabilities, Rerank()]) as ranked:
        assert ranked.resolve_id("Ministry of Health", **options) is None
    # A region names no country.
    options["context"] = {"parent_ids": ["Europe"]}
    assert auto.resolve_id(MINISTRY, **options) is not None
    # Without a country, the first candidate is as good as another.
    assert auto.resolve_id(MINISTRY, on_ambiguous="best") is not None


@pytest.mark.parametrize(
    ("name", "agency"),
    [
        # No other country has one.
        ("Department for International Development", "org/oecd:agency:GBR:1"),
        # The text has the country, or the acronym of one agency.
        ("International Development Research Centre", "org/oecd:agency:CAN:2"),
        ("US Department of Agriculture", "org/oecd:agency:USA:2"),
        ("USDA", "org/oecd:agency:USA:2"),
        ("Department of Agriculture (USDA)", "org/oecd:agency:USA:2"),
        ("Socialist Party USA", "politicalParty/SocialistPartyUSA"),
        # The ID has the name "Independent", which needs the country.
        ("politicalParty/Independent", "politicalParty/Independent"),
    ],
)
def test_a_name_that_one_agency_has_needs_no_country(auto, org, name, agency):
    for resolver in (auto, org):
        assert resolver.resolve_id(name) == agency
        assert resolver.resolve_id(name, context={"country": "KE"}) == agency


@pytest.mark.parametrize(
    ("text", "agency"),
    [
        ("The U.S. Department of Commerce said so.", "org/oecd:agency:USA:16"),
        (
            "The Department of Commerce of the United States said so.",
            "org/oecd:agency:USA:16",
        ),
        ("Thailand's Ministry of Commerce said so.", "org/oecd:agency:THA:5"),
        ("The Ministry of Commerce of Thailand said so.", "org/oecd:agency:THA:5"),
        ("The Ministry of Commerce (Thailand)", "org/oecd:agency:THA:5"),
        ("The Ministry of Commerce of Kenya said so.", None),
        ("Thailand said that the Ministry of Commerce agrees.", None),
        ("The Kenyan Ministry of Commerce, Thailand and Norway agreed.", None),
        ("Members: Kenya, Thailand\nMinistry of Commerce", None),
        # The bank of that name belongs to no country.
        ("The Export Import Bank of Kenya said so.", None),
        ("The U.S. Republican Party said so.", "politicalParty/RepublicanParty"),
        ("The Green Party of Germany said so.", None),
        ("The European Liberal, Democrat and Reform Party said so.", None),
        # The name goes on, so it is the department of a state.
        ("Washington State Department of Commerce", None),
        ("The State Department said so.", "org/oecd:agency:USA:11"),
        (
            "The State Department of the United States said so.",
            "org/oecd:agency:USA:11",
        ),
        ("The State Department of USA said so.", "org/oecd:agency:USA:11"),
        ("The Global Fund of Geneva said so.", "org/oecd:provider:1312"),
    ],
)
def test_parse_reads_the_country_beside_a_name_that_needs_it(auto, text, agency):
    found = [e.entity_id for e in auto.parse(text).entities if e.pack_id == "org"]
    assert found == ([agency] if agency else [])


@pytest.mark.parametrize(
    ("name", "home", "other"),
    [
        ("National Science Foundation", "US", "LK"),
        ("Bureau of Labor Statistics", "US", "PH"),
        ("Central Statistics Office", "IE", "ZM"),
        ("Department of Housing and Urban Development", "US", "NP"),
        ("EPA", "US", "GH"),
        ("DOL", "US", "PH"),
        ("Department of Defense (DOD)", "US", "PH"),
        ("Ministry of Economy and Finance (MEF)", "IT", "KH"),
    ],
)
def test_a_name_that_many_countries_can_have_is_not_that_of_another_country(
    auto, org, name, home, other
):
    for resolver in (auto, org):
        agency = resolver.resolve_id(name)
        assert agency is not None
        assert resolver.resolve_id(name, context={"country": home}) == agency
        assert not resolver.resolve(name, context={"country": other}).is_resolved


def test_a_name_that_the_caller_gave_an_agency_needs_no_country(org):
    rows = [{"name": MINISTRY, "oecd:agency": "CZE:9"}]
    with org.augment(
        rows, link_on=["oecd:agency"], add_aliases="name", cache=False
    ) as own:
        assert own.resolve_id(MINISTRY) == CZECH_MINISTRY


@pytest.mark.parametrize(
    ("name", "context", "entity_id"),
    [
        ("Ministry of Finance", {"country": "CZ"}, "org/oecd:agency:CZE:3"),
        # More donors have this name than one lookup returns.
        ("Ministry of Foreign Affairs", {"country": "CZE"}, "org/oecd:agency:CZE:2"),
        (
            "Ministry of Finance",
            {"country": "NO", "parent_ids": ["country/CZE", "country/NOR"]},
            "org/oecd:agency:NOR:13",
        ),
        ("Ministry of Finance", {"country": "KE"}, None),
        ("Ministerio de Hacienda", {"country": "ES"}, "org/oecd:agency:ESP:14"),
        ("Ministerio de Hacienda", {"country": "CO"}, None),
        ("Ministerio de Hacienda", {}, None),
        ("Ministerio de Finanzas", {"country": "CZ"}, "org/oecd:agency:CZE:3"),
        (
            "Ministère de l'Europe et des Affaires étrangères",
            {"country": "FR"},
            "org/oecd:agency:FRA:6",
        ),
        # Albania has a ministry for Europe and foreign affairs too.
        (
            "Ministère de l'Europe et des Affaires étrangères",
            {"country": "AL"},
            None,
        ),
        # Two agencies of Croatia have the name.
        (
            "Ministère de la Démographie et de l'Immigration",
            {"country": "HR"},
            None,
        ),
        ("SEDATU", {"country": "MX"}, "org/oecd:agency:MEX:15"),
        # A misspelt name counts as the name.
        ("ministry of finnance", {"country": "CZ"}, "org/oecd:agency:CZE:3"),
        # So does one typed without its accents, "Ministère des finances".
        ("ministere des finances", {"country": "CZ"}, "org/oecd:agency:CZE:3"),
        # The name is stored with commas.
        (
            "Ministere federal de l'agriculture, de la foresterie, de la protection "
            "du climat et de l'environnement, des regions et de la gestion d'eau",
            {"country": "AT"},
            "org/oecd:agency:AUT:10",
        ),
        # The British department has a longer name.
        ("Department of Energy", {"country": "GB"}, None),
        # An agency of Peru has the acronym of the international organization.
        ("OSCE", {"country": "PE"}, "org/oecd:agency:PER:10"),
    ],
)
def test_country_chooses_between_agencies_with_the_same_name(
    auto, org, name, context, entity_id
):
    for resolver in (auto, org):
        result = resolver.resolve(name, context=context)
        assert result.entity_id == entity_id
        assert result.is_ambiguous is (entity_id is None)


@pytest.mark.parametrize(
    ("name", "country", "entity_id"),
    [
        ("Ministry of Development Cooperation", "NLD", None),
        ("Ministry for Development Cooperation", "SWE", None),
        # The German ministry is "for Economic Cooperation and Development".
        ("Ministry for Development Cooperation", "DEU", None),
        ("Ministère de l'Economie et des Finances", "SEN", None),
        # The Thai ministry has the name with its accents.
        ("ministere du travail", "SEN", None),
        # The text has the country.
        ("Croatian Civil Aviation", "SEN", "org/oecd:agency:HRV:29"),
        ("Croatian Civil Aviation", "HR", "org/oecd:agency:HRV:29"),
        # The whole name, also without its accents, with a word of its donor only.
        ("GIZ", "SEN", "org/oecd:agency:DEU:52"),
        ("Agence Francaise de Developpement", "SEN", "org/oecd:agency:FRA:3"),
        ("Agence Française de Dévelopement", "SEN", "org/oecd:agency:FRA:3"),
        ("Japan International Cooperation Agncy", "SEN", "org/oecd:agency:JPN:8"),
    ],
)
def test_part_of_a_name_is_no_agency_of_another_country(
    auto, org, name, country, entity_id
):
    for resolver in (auto, org):
        result = resolver.resolve(name, context={"country": country})
        assert result.entity_id == entity_id


def test_the_callers_own_organization_comes_before_an_agency(org):
    rows = [{"name": MINISTRY, "undata": "own1"}]
    with org.augment(
        rows, link_on=["undata"], on_miss="mint", namespace="own", cache=False
    ) as resolver:
        for country in ("CZ", "KE"):
            result = resolver.resolve(MINISTRY, context={"country": country})
            assert result.entity_id.startswith("own/")


def test_donor_scope_picks_the_ministry_of_a_shared_name(org):
    name = "Ministry of Foreign Affairs"
    assert org.resolve(name).is_ambiguous
    for donor in ("NOR", "DNK"):
        result = org.resolve(name, context={"parent_ids": [f"country/{donor}"]})
        ids = [result.entity_id or "", *(c.entity_id for c in result.candidates)]
        assert all(i.startswith(f"org/oecd:agency:{donor}:") for i in ids if i)


@pytest.mark.parametrize(
    ("name", "entity_id"),
    [
        ("AIIB", "org/oecd:provider:1024"),
        # A multilateral agency, with a number for its donor.
        ("CTF", "org/oecd:agency:1011:10"),
    ],
)
def test_organizations_without_a_donor_country_stay_in_scope(org, name, entity_id):
    result = org.resolve(name, context={"parent_ids": ["country/KEN"]})
    ids = {result.entity_id, *(c.entity_id for c in result.candidates)}
    assert entity_id in ids


def test_parents_that_are_not_countries_scope_nothing(org):
    context = {"parent_ids": ["org/oecd:provider:68"]}
    assert org.resolve_id("Norfund", context=context) == "org/oecd:agency:NOR:8"


def test_scope_applies_to_explicit_codes_and_bulk_rows(org):
    code = "CZE:9"
    system = "oecd:agency"
    assert org.resolve_id(code, from_system=system) == CZECH_MINISTRY
    scope = {"parent_ids": ["country/KEN"]}
    scoped = org.resolve(code, from_system=system, context=scope)
    assert scoped.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
    [rule] = scoped.explain().applied_rules
    assert "org_donor_scope_constraint" in rule
    rows = org.bulk(
        values=[MINISTRY, MINISTRY],
        context={"parent_ids": pd.Series([["country/KEN"], ["country/CZE"]])},
        to="oecd:agency",
        on_no_match="null",
    )
    assert rows == [None, code]


def test_a_name_typed_on_another_keyboard_is_found(auto, org):
    """Accents and joined letters are corrections, and the form of an apostrophe is not."""
    npif = "Fonds de mise en oeuvre du protocole de Nagoya (NPIF)"
    for resolver in (auto, org):
        fund = resolver.resolve(npif)
        assert (fund.entity_id, fund.is_spelling_correction) == (
            "org/oecd:agency:811:14",
            True,
        )
        unicef = resolver.resolve(
            "United Nations Children\N{RIGHT SINGLE QUOTATION MARK}s Fund"
        )
        assert unicef.entity_id == "org/oecd:provider:963"
        assert unicef.match_tier is MatchTier.EXACT_NAME
