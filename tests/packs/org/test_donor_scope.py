"""A donor country in ``parent_ids`` rules out other donors' agencies."""

from collections.abc import Iterator

import pandas as pd
import pytest

from resolvekit import Resolver
from resolvekit._core.model import MatchTier, ReasonCode, ResolutionStatus

MINISTRY = "Ministry of Industry and Trade"
CZECH_MINISTRY = "org/oecd:agency:CZE:9"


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
        assert resolver.resolve(MINISTRY).entity_id == CZECH_MINISTRY
        scoped = resolver.resolve(MINISTRY, context=context)
        assert scoped.status is ResolutionStatus.NO_MATCH
        assert not scoped.candidates
    assert scoped.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
    [rule] = scoped.explain().applied_rules
    assert "org_donor_scope_constraint" in rule


def test_in_scope_ministry_still_matches(auto):
    for parents in (["country/CZE"], ["country/KEN", "country/CZE"]):
        assert (
            auto.resolve_id(MINISTRY, context={"parent_ids": parents}) == CZECH_MINISTRY
        )


def test_country_stays_a_hint(auto):
    context = {"country": "KE"}
    assert auto.resolve_id(MINISTRY, context=context) == CZECH_MINISTRY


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
        # Two agencies of Mexico have the name.
        ("SEDATU", {"country": "MX"}, None),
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
        # Only the Thai ministry has the name, and others have a longer one.
        ("ministere du travail", {"country": "FR"}, None),
        # The British department has a longer name.
        ("Department of Energy", {"country": "GB"}, None),
        # The international organization is no agency of a donor.
        ("OSCE", {"country": "PE"}, None),
    ],
)
def test_country_chooses_between_agencies_with_the_same_name(
    auto, org, name, context, entity_id
):
    for resolver in (auto, org):
        result = resolver.resolve(name, context=context)
        assert result.entity_id == entity_id
        assert result.is_ambiguous is (entity_id is None)


def test_country_leaves_a_tie_with_the_callers_own_organization(org):
    rows = [{"name": MINISTRY, "undata": "own1"}]
    with org.augment(
        rows, link_on=["undata"], on_miss="mint", namespace="own", cache=False
    ) as resolver:
        for country in ("CZ", "KE"):
            result = resolver.resolve(MINISTRY, context={"country": country})
            assert result.is_ambiguous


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
    assert org.resolve_id(MINISTRY, context=context) == CZECH_MINISTRY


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
