"""Tests for the runner over several packs."""

import pytest

from resolvekit._core.engine.multi_runner import MultiPackRunner
from resolvekit._core.model import (
    EntityRecord,
    MatchTier,
    NameRecord,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._packs.geo import GeoPack
from resolvekit._packs.org import OrgPack
from tests.conftest import MockEntityStore, make_query


def _record(entity_id: str, kind: str, name: str, *aliases: str) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type=kind,
        canonical_name=name,
        canonical_name_norm=name.lower(),
        names=[
            NameRecord(value=alias, value_norm=alias.lower(), kind="acronym")
            for alias in aliases
        ],
    )


def _resolve(
    text: str,
    *,
    geo: list[EntityRecord],
    org: list[EntityRecord],
    codes: dict[tuple[str, str], list[str]] | None = None,
) -> ResolutionResult:
    runner = MultiPackRunner(
        packs={"geo": GeoPack(), "org": OrgPack()},
        stores={
            "geo": MockEntityStore({one.entity_id: one for one in geo}, codes=codes),
            "org": MockEntityStore({one.entity_id: one for one in org}),
        },
    )
    return runner.resolve(make_query(text), ResolutionContext())


USA = _record("country/USA", "geo.country", "United States")


def test_the_pack_that_has_the_name_answers():
    union = _record("org/EU", "org.igo", "European Union", "EU")
    result = _resolve("EU", geo=[USA], org=[union])
    assert (result.entity_id, result.pack_id) == ("org/EU", "org")


def test_a_text_that_no_pack_has_is_no_match():
    assert _resolve("NonExistent", geo=[USA], org=[]).status is (
        ResolutionStatus.NO_MATCH
    )


def test_each_pack_needs_a_store():
    with pytest.raises(ValueError, match="No store configured"):
        MultiPackRunner(packs={"geo": GeoPack()}, stores={})


def test_a_code_comes_before_an_acronym_of_another_pack():
    fund = _record("org/US_Fund", "org.fund", "US Development Fund", "US")
    result = _resolve(
        "US", geo=[USA], org=[fund], codes={("iso2", "us"): ["country/USA"]}
    )
    assert (result.entity_id, result.pack_id) == ("country/USA", "geo")
    assert result.match_tier is MatchTier.EXACT_CODE


def test_one_name_in_two_packs_is_ambiguous():
    result = _resolve(
        "Nordic",
        geo=[_record("geo/Nordic", "geo.region", "Nordic")],
        org=[_record("org/Nordic", "org.institution", "Nordic")],
    )
    assert result.status is ResolutionStatus.AMBIGUOUS
    assert result.match_tier is MatchTier.EXACT_NAME
    assert result.reasons == (ReasonCode.AMBIGUOUS_DOMAIN_COLLISION,)
    assert {candidate.pack_id for candidate in result.candidates} == {"geo", "org"}
