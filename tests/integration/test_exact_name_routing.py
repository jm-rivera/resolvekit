"""Automatic routing keeps the pack that holds the query as an exact name."""

from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit.core.engine import Router, RoutingDecision
from resolvekit.core.model import (
    MatchTier,
    Query,
    ResolutionContext,
    ResolutionStatus,
)

_COUNTRIES = Path(str(files("resolvekit"))) / "_data" / "geo" / "countries"

_NAMES = {
    "ECOWAS": "ec",
    "Care Australia": "in",
    "Save the Children Somalia": "no",
    "Bancoland": "usa",
}


@pytest.fixture(scope="module")
def custom() -> Iterator[Resolver]:
    """The caller's own organizations beside the bundled countries."""
    rows = [
        {"id": f"mine/{i}", "name": name, "alias": alias}
        for i, (name, alias) in enumerate(_NAMES.items())
    ]
    with (
        Resolver.from_records(
            rows,
            domain="org",
            name="name",
            id="id",
            aliases="alias",
            cache=False,
            warm=False,
        ) as orgs,
        Resolver.from_datapacks(
            datapack_paths=[_COUNTRIES, orgs._selection.bases[0].load_path],
            warm=False,
        ) as resolver,
    ):
        yield resolver


@pytest.fixture(scope="module")
def bundled() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize("text", [*_NAMES, *_NAMES.values()])
def test_custom_org_is_found_by_every_name_and_alias(custom, text):
    owner = next(
        f"org/mine/{i}" for i, item in enumerate(_NAMES.items()) if text in item
    )
    assert custom.resolve_id(text) == owner


def test_custom_alias_equal_to_a_code_stays_ambiguous(custom):
    result = custom.resolve("EC", as_result=True)
    assert result.is_ambiguous
    assert {c.entity_id for c in result.candidates} == {"country/ECU", "org/mine/0"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ORANGE", "figi/BBG001S8C6V8"),
        ("Arcadia", "org/oecd:provider:1637"),
        ("ECOWAS", "Economic_Community_of_West_African_States"),
        ("DANIDA", "org/oecd:agency:DNK:2"),
        ("Bank of Thailand", "org/oecd:agency:THA:22"),
        # This name is stored with its punctuation.
        (
            "Central Statistics Office (CSO), Ireland",
            "dc/s/CentralStatisticsOfficeCsoIreland",
        ),
    ],
)
def test_bundled_org_name_resolves_to_its_owner(bundled, text, expected):
    assert bundled.resolve_id(text) == expected


@pytest.mark.parametrize("text", ["in", "no", "and", "de", "ec", "Aus", "In", "No."])
def test_short_words_do_not_match_bundled_abbreviations(bundled, text):
    result = bundled.resolve(text, as_result=True)
    assert result.status is ResolutionStatus.NO_MATCH


@pytest.mark.parametrize(
    ("text", "owners"),
    [
        ("CIRAD", {"org/oecd:agency:FRA:46", "org/oecd:agency:FRA:47"}),
        ("UNAIDS", {"UNAIDS", "org/oecd:agency:971:1", "org/oecd:provider:971"}),
        (
            "UNICEF",
            {
                "UNICEF",
                "UN_Children_Fund",
                "org/oecd:agency:963:1",
                "org/oecd:agency:1022:4",
            },
        ),
        (
            "WFP",
            {
                "WFP",
                "UN_World_Food_Programme",
                "org/oecd:agency:966:1",
                "org/oecd:agency:1022:8",
            },
        ),
    ],
)
def test_shared_name_lists_every_owner(bundled, text, owners):
    result = bundled.resolve(text, as_result=True)
    assert result.is_ambiguous
    assert owners <= {c.entity_id for c in result.candidates}


def test_corrected_country_ranks_below_the_orgs_named_so(bundled):
    result = bundled.resolve("CIRAD", as_result=True)
    assert result.match_tier is MatchTier.EXACT_NAME
    assert not result.is_spelling_correction
    assert [c.is_spelling_correction for c in result.candidates] == [False, False, True]
    assert result.candidates[-1].entity_id == "country/TCD"


@pytest.mark.parametrize(
    ("text", "iso3"),
    [
        ("Russia", "RUS"),
        ("Bulgaria", "BGR"),
        ("Thailand", "THA"),
        ("Malta", "MLT"),
        # The country is found by correcting this to "thailand".
        ("Thailande", "THA"),
    ],
)
def test_country_wins_over_the_agency_named_after_it(bundled, text, iso3):
    result = bundled.resolve(text, as_result=True)
    assert result.entity_id == f"country/{iso3}"
    assert result.candidates[0].entity_id == f"country/{iso3}"
    assert result.candidates[-1].entity_id == f"org/oecd:agency:{iso3}:1"
    assert result.candidates[-1].pack_id == "org"


@pytest.mark.parametrize(
    ("text", "country"), [("CAF", "country/CAF"), ("EC", "country/ECU")]
)
def test_code_match_lists_the_organizations_sharing_it(bundled, text, country):
    result = bundled.resolve(text, to=None, as_result=True)
    assert result.entity_id == country
    assert result.match_tier is MatchTier.EXACT_CODE
    others = [c for c in result.candidates if c.pack_id == "org"]
    assert others and all(c.match_tier is MatchTier.EXACT_NAME for c in others)


def test_country_is_routed_when_the_text_looks_like_an_acronym(bundled):
    assert bundled.resolve_id("G B") == "country/GBR"


def test_requested_type_limits_routing(bundled):
    result = bundled.resolve(
        "CIRAD", context={"entity_types": {"geo.country"}}, as_result=True
    )
    assert all(c.pack_id == "geo" for c in result.candidates)


def test_spelling_correction_flag_survives_copies_and_caches(bundled):
    first = bundled.resolve("Germny", as_result=True)
    cached = bundled.resolve("Germny", as_result=True)
    id_only = bundled._resolve_flow.decide(
        "Germny",
        normalized_domain=None,
        context=None,
        from_system=None,
        id_only=True,
    )
    assert id_only.candidates == ()
    for result in (first, cached, id_only, first.model_copy()):
        assert result.entity_id == "country/DEU"
        assert result.match_tier is MatchTier.EXACT_NAME
        assert result.is_spelling_correction
    assert first.candidates[0].model_copy().is_spelling_correction
    assert first.to_dict()["is_spelling_correction"] is True


def test_literal_match_is_not_a_spelling_correction(bundled):
    result = bundled.resolve("Germany", as_result=True)
    assert not result.is_spelling_correction
    assert not result.candidates[0].is_spelling_correction


def test_search_hits_carry_the_flag(bundled):
    hits = bundled.diagnostics.search("Germny")
    assert hits[0].entity_id == "country/DEU"
    assert hits[0].is_spelling_correction


class _GeoOnlyRouter(Router):
    def route(self, query: Query, context: ResolutionContext) -> RoutingDecision:
        return RoutingDecision(target_packs=["geo"])


def test_custom_router_decision_is_kept(bundled, monkeypatch):
    monkeypatch.setattr(bundled._runner, "_router", _GeoOnlyRouter())
    details = bundled._runner.resolve_detailed(
        bundled._query_preparer.prepare_query("ECOWAS", None, None)[0],
        ResolutionContext(),
    )
    assert details.result.entity_id != "Economic_Community_of_West_African_States"
    assert [pack for pack, _ in details._pack_normalizations] == ["geo"]


def test_failing_lookup_is_reported_instead_of_skipping_the_pack(bundled, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("disk")

    monkeypatch.setattr(bundled._runner._stores["org"], "lookup_name_exact", fail)
    query, context = bundled._query_preparer.prepare_query("Finland", None, None)
    result = bundled._runner.resolve(query, context)
    assert "org" in dict(result._pack_failures)
