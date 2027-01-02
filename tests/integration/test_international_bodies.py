"""The domain and type "org" hold the international bodies that have ``geo`` IDs."""

import sqlite3
import warnings

import pytest

from resolvekit import Resolver
from resolvekit._core.model import ReasonCode
from resolvekit.capabilities import Corrections
from resolvekit.specs import Column

BODIES = {
    "UN": "groups/UN",
    "European Union": "EuropeanUnion",
    "NATO": "groups/NATO",
    "OECD": "groups/OECD",
    # UN statistics list the last three as areas.
    "ECOWAS": "undata-geo/G00500250",
    "COMESA": "undata-geo/G00500159",
    "GCC": "undata-geo/G00500180",
    "Gulf Cooperation Council": "undata-geo/G00500180",
    "Commonwealth of Independent States": "undata-geo/G00500160",
    "Organisation of Islamic Cooperation": "undata-geo/G00500460",
    "West African Economic Community": "undata-geo/G00500560",
    "Development Assistance Committee (DAC)": "undata-geo/G00500200",
}
PLACES = ("country/", "m49/", "wikidataId/")
SCOPES = [{"domain": "org"}, {"context": {"entity_types": ["org"]}}]
BODY_TYPES = ["org.institution", "geo.organization", "geo.continental_union"]
NAMED_TYPES = {"context": {"entity_types": BODY_TYPES}}


@pytest.fixture(scope="module")
def bundled():
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize("scope", [*SCOPES, NAMED_TYPES])
def test_every_call_finds_the_bodies_and_no_place(bundled, scope):
    lists = ["Least Developed Countries", "World Bank Low-Income Countries"]
    # The last one is a region and part of the full name of COMESA.
    region = "Eastern and Southern Africa"
    texts = [*BODIES, *lists, "France", "Eastern Asia", "Africa", region]
    expected = [*BODIES.values(), *[None] * 6]
    assert [bundled.resolve_id(text, **scope) for text in texts] == expected
    rows = bundled.bulk(texts, **scope).source
    assert [row.entity_id for row in rows] == expected
    candidates = [
        candidate.entity_id
        for text in ("Frnce", "Eastern Asia", "Africa")
        for candidate in bundled.resolve(text, **scope).candidates
    ]
    # A type that the caller asks for is a filter, so what it leaves out is listed.
    if scope in SCOPES:
        assert not [one for one in candidates if one.startswith(PLACES)]

    # Without a match, "Kenia" would be a mention of its own.
    text = "Kenia and Bangladseh left NATO, and Africa did"
    parsed = bundled.parse(text, include_nil=True, correct_spelling=True, **scope)
    assert not parsed.dropped_spans
    assert [one.entity_id for one in parsed.entities] == ["groups/NATO"]
    [found] = bundled.parse("The G7 met", **scope).entities
    ids = [one.entity_id for one in found.resolution.candidates]
    assert (found.entity_id, ids) == ("groups/G7", ["groups/G7"])
    choices = ["groups/NATO", "groups/OECD", "country/FRA"]
    assert bundled.snap(query="NATO", candidates=choices, **scope) == "groups/NATO"
    assert bundled.snap(query="France", candidates=choices, **scope) is None
    assert bundled.snap(query=region, candidates=["COMESA", "NATO"], **scope) is None
    # An ID is read without a search for names.
    assert bundled.snap(query="groups/UN", candidates=["groups/UN"], **scope)
    assert not bundled.snap(query="country/FRA", candidates=["country/FRA"], **scope)


def test_the_acronym_of_another_body_is_no_typo(bundled):
    """One letter separates each text from "EFTA", "NAFTA", "APEC", "CEMAC" or "OAS"."""
    bodies = {
        "CEFTA": "undata-geo/G00500290",
        "CAFTA": "undata-geo/G00500440",
        "SAFTA": None,
        "CAPEC": None,
        "CELAC": None,
        "CEEAC": None,
        "OAU": None,
    }
    with Resolver.auto(domains=["geo"], warm=False) as places:
        for resolver in (bundled, places):
            for text, body in bodies.items():
                for query in (text, f"the {text}", f"{text} countries"):
                    assert resolver.resolve(query).entity_id is None, query
                assert not resolver.parse(text, correct_spelling=True).entities
                if body:
                    listed = resolver.resolve(text).candidates
                    assert body in [candidate.entity_id for candidate in listed]
                    assert resolver.snap(query=text, candidates=[body]) is None
    typos = {
        "COMESSA": "undata-geo/G00500159",
        "CEMAC": "undata-geo/G00500220",
        "Eurpean Union": "EuropeanUnion",
        "Mercosul": "groups/MERCOSUR",
    }
    assert {text: bundled.resolve_id(text) for text in typos} == typos


def test_searches_and_names_give_the_bodies_and_no_place(bundled):
    for scope in ({"domain": "org"}, {"entity_type": "org"}):
        found = bundled.suggest("united nations", top_k=1, **scope)
        assert [one.entity_id for one in found] == ["groups/UN"]
        found = bundled.suggest("france", top_k=50, **scope)
        assert found
        assert not [one for one in found if one.entity_id.startswith(PLACES)]
    ids = {entity_id for _, entity_id in bundled.names(domain="org")}
    assert ids.issuperset(BODIES.values())
    assert not [one for one in ids if one.startswith(PLACES)]


def test_each_type_has_the_records_it_names(bundled):
    body, countries = "undata-geo/G00500250", "groups/UN.LDC"
    kinds = [bundled.entity(one).entity_type for one in (body, countries)]
    assert kinds == ["geo.organization", "geo.region"]
    only = {"entity_types": ["geo.organization"]}
    assert bundled.resolve_id("ECOWAS", context=only) == body
    assert bundled.resolve_id("Least Developed Countries", context=only) is None


def test_an_id_or_code_of_a_place_stays_out(bundled):
    assert bundled.entity("groups/UN", domain="org").entity_type == "geo.organization"
    assert bundled.entity("country/FRA", domain="org") is None
    assert bundled.resolve_id("918", from_system="oecd:provider", domain="org") == (
        "EuropeanUnion"
    )
    assert bundled.resolve_id("FRA", from_system="iso3", domain="org") is None
    for text in ("FRA", "France"):
        report = bundled.diagnostics.inspect(text, domain="org")
        assert not [*report.exact_code_matches, *report.exact_name_matches]
    # A capability that wins over codes takes another way to the lookup.
    own = [*bundled.capabilities, Corrections({"x": "groups/UN"})]
    with bundled.variant(capabilities=own) as corrected:
        assert corrected.resolve_id("FRA", from_system="iso3", domain="org") is None


@pytest.mark.parametrize("scope", SCOPES)
def test_only_a_filter_of_the_caller_is_a_reason(bundled, scope):
    for text in ("AUT", "Eastern Asia"):
        result = bundled.resolve(text, **scope)
        assert ReasonCode.FILTERED_BY_CONSTRAINT not in result.reasons
        assert (ReasonCode.NO_CANDIDATES in result.reasons) is not bool(
            result.candidates
        )
        assert not result.explain().applied_rules
    given = scope.get("context", {})
    for own in ({"country": "KEN"}, {"as_of": "1940-01-01"}):
        result = bundled.resolve("NATO", **{**scope, "context": {**given, **own}})
        assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)


def test_an_abbreviation_outside_capitals_needs_the_type(bundled):
    texts = ["un", "eu", "Eu", "g7", "fao", "who"]
    for scope in ({}, {"domain": "org"}, {"domain": ["geo", "org"]}):
        assert [bundled.resolve_id(text, **scope) for text in texts] == [None] * 6
    typed = {"context": {"entity_types": ["org"]}}
    answers = [bundled.resolve_id(text, **typed) for text in texts]
    assert None not in answers
    assert answers == [bundled.resolve_id(text.upper(), **typed) for text in texts]

    country = {"entity_types": ["geo.country"]}
    found = bundled.bulk(["uk", "drc", "us", "eu", "roc"], context=country)
    assert [row.entity_id for row in found] == [
        "country/GBR",
        "country/COD",
        "country/USA",
        None,
        None,  # "ROC" is no name of a country either.
    ]
    # A code comes before the abbreviation of a group, as in capitals.
    places = {"entity_types": ["geo", "org"]}
    found = bundled.bulk(["au", "ec", "usa", "fao"], context=places)
    assert [row.entity_id for row in found] == [
        "country/AUS",
        "country/ECU",
        "country/USA",
        bundled.resolve_id("FAO"),
    ]
    assert bundled.resolve_id("au", domain="geo") is None
    # The company has the name as it is written, and the agency only in capitals.
    company, agency = (bundled.resolve_id(text, **typed) for text in ("Gap", "GAP"))
    assert company == bundled.resolve_id("Gap") != agency
    # "CAF" is also a bank, and "É.-U." the United States.
    for text in ("caf", "CAF"):
        bank = bundled.resolve_id(text, context=places, prefer_types="org")
        assert bank == "org/oecd:provider:1015"
    for text in ("(eu)", "van (France)", "al, USA"):
        assert bundled.resolve_id(text, context=country) is None

    for kinds in (["org"], ["geo.country"], ["geo"]):
        text = "He can echo those who read the drc file."
        parsed = bundled.parse(text, context={"entity_types": kinds})
        assert not parsed.entities


def test_the_two_domains_together_do_not_share_the_answers_of_one(bundled):
    assert bundled.resolve_id("France", domain=["geo", "org"]) == "country/FRA"
    assert bundled.resolve_id("France", domain="org") is None


def test_the_type_org_is_known_without_the_modules_of_the_domain():
    with (
        Resolver.auto(domains=["geo"], warm=False) as places,
        warnings.catch_warnings(),
    ):
        warnings.simplefilter("error")
        context = {"entity_types": ["org"]}
        assert places.resolve_id("NATO", context=context) == "groups/NATO"
        [found] = places.suggest("nato", entity_type="org", top_k=1)
        members = places.within("G20", entity_type="org", to="dcid")
    assert found.entity_id == "groups/NATO"
    assert "EuropeanUnion" in members


@pytest.mark.parametrize("name", ["Russia", "CAF", "OSCE", "Bank of Thailand", "FIN"])
def test_the_names_of_other_organizations_keep_their_answer(bundled, name):
    """The bodies add no candidate and no doubt where the name is not theirs."""
    with Resolver.auto(domains=["org"], warm=False) as alone:
        expected = alone.resolve(name)
        found = bundled.resolve(name, domain="org")
        assert (found.status, found.entity_id) == (expected.status, expected.entity_id)


def test_the_near_misses_of_organizations_and_of_bodies_are_in_one_list(bundled):
    for text, listed in (
        ("African", {"groups/AU", "West_African_Development_Bank"}),
        ("AIEAx", {"org/oecd:provider:944"}),  # the IAEA in French
    ):
        found = bundled.resolve(text, domain="org")
        assert found.entity_id is None
        assert listed <= {candidate.entity_id for candidate in found.candidates}


@pytest.mark.parametrize("scope", SCOPES)
def test_a_failure_to_read_the_bodies_is_an_error(monkeypatch, scope):
    with Resolver.auto(warm=False) as resolver:

        def fail(*args, **kwargs):
            raise sqlite3.DatabaseError("read")

        store = resolver._runner.store_for_domain("geo")
        monkeypatch.setattr(store, "list_entities_by_type", fail)
        result = resolver.resolve("NATO", **scope)
        assert result.reasons == (ReasonCode.INTERNAL_ERROR,)


def test_a_resolver_of_organizations_can_add_the_module_with_the_bodies():
    modules = ["org.institutions", "geo.continental_unions"]
    with Resolver.from_modules(module_ids=modules, warm=False) as resolver:
        texts = ["NATO", "Asian Development Bank", "France"]
        found = [resolver.resolve_id(text, domain="org") for text in texts]
    assert found == ["groups/NATO", "org/oecd:provider:915", None]


@pytest.mark.parametrize("types", [["clinic", "geo.organization"], ["org.clinic"]])
def test_part_of_a_name_finds_a_type_of_the_user(types):
    regions = ["Port Zuma Harbour", "Kitale Lakeside", "Verda Coastal Zone"]
    rows = [{"name": f"{name} Clinic", "type": types[0]} for name in regions]
    kind = Column("type")
    with Resolver.from_records(
        rows, name="name", entity_type=kind, domain="geo"
    ) as resolver:
        found = resolver.resolve_id(regions[0], context={"entity_types": types})
        assert resolver.entity(found).canonical_name == f"{regions[0]} Clinic"
