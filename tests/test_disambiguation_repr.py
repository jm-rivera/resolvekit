"""Tests that an ambiguous result shows where each candidate is."""

from __future__ import annotations

from typing import Any

import pytest

from resolvekit import Resolver
from resolvekit._core.model import CodeRecord, EntityRecord, RelationRecord
from resolvekit._core.model.result import (
    CandidateSummary,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from tests.conftest import MockEntityStore, single_pack_runner


def _ambiguous(
    candidates: list[CandidateSummary] | None = None,
    *,
    query_text: str | None = "Paris",
) -> ResolutionResult:
    if candidates is None:
        candidates = [
            CandidateSummary(
                entity_id="city/paris-fr",
                score=0.85,
                canonical_name="Paris",
                entity_type="geo.city",
                pack_id="geo-FR",
                parent_country="FR",
                parent_name="France",
            ),
            CandidateSummary(
                entity_id="city/paris-tx",
                score=0.82,
                canonical_name="Paris",
                entity_type="geo.city",
                pack_id="geo-US",
                parent_country="US",
                parent_name="Texas",
            ),
        ]
    return ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
        candidates=candidates,
        query_text=query_text,
    )


class TestCandidateSummaryParentFields:
    def test_default_none(self) -> None:
        cand = CandidateSummary(entity_id="city/paris-fr", score=0.9)
        assert cand.parent_name is None
        assert cand.parent_country is None

    def test_fields_roundtrip(self) -> None:
        cand = CandidateSummary(
            entity_id="city/paris-fr",
            score=0.9,
            parent_name="France",
            parent_country="FR",
        )
        assert cand.parent_name == "France"
        assert cand.parent_country == "FR"

    def test_frozen_model(self) -> None:
        cand = CandidateSummary(entity_id="city/X", score=0.9)
        with pytest.raises(Exception):
            cand.parent_name = "foo"  # type: ignore[misc]


class TestAmbiguousReprWithParentContext:
    def test_repr_starts_with_ambiguous_candidates(self) -> None:
        r = repr(_ambiguous())
        assert r.startswith("AMBIGUOUS — candidates:")

    def test_repr_shows_parent_name_for_same_canonical_name(self) -> None:
        r = repr(_ambiguous())
        assert "France" in r
        assert "Texas" in r

    def test_repr_shows_parent_country_fallback_when_no_parent_name(self) -> None:
        candidates = [
            CandidateSummary(
                entity_id="city/paris-fr",
                score=0.85,
                canonical_name="Paris",
                parent_country="FR",
            ),
            CandidateSummary(
                entity_id="city/paris-tx",
                score=0.82,
                canonical_name="Paris",
                parent_country="US",
            ),
        ]
        r = repr(_ambiguous(candidates))
        assert "FR" in r
        assert "US" in r

    def test_repr_shows_score(self) -> None:
        r = repr(_ambiguous())
        assert "score=0.85" in r
        assert "score=0.82" in r

    def test_repr_shows_the_id_of_each_candidate(self) -> None:
        r = repr(_ambiguous())
        assert "city/paris-fr" in r
        assert "city/paris-tx" in r

    def test_repr_no_match_in_ambiguous(self) -> None:
        r = repr(_ambiguous())
        assert "NO_MATCH" not in r


class TestResolvedPathNoParentLookup:
    def test_resolved_candidate_parent_fields_are_none(self) -> None:
        cand = CandidateSummary(
            entity_id="country/FRA",
            score=0.99,
            canonical_name="France",
            entity_type="geo.country",
        )
        result = ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id="country/FRA",
            score=0.99,
            pack_id="geo",
            candidates=[cand],
        )
        for c in result.candidates:
            assert c.parent_name is None
            assert c.parent_country is None


@pytest.mark.parametrize("iso2", ["US", "US-TX"])
def test_a_city_is_told_apart_by_its_region_and_the_code_of_its_country(
    iso2: str,
) -> None:
    def record(
        entity_id: str, kind: str, name: str, parent: str | None = None, **fields: Any
    ) -> EntityRecord:
        links = [
            RelationRecord(relation_type="contained_in", target_id=one)
            for one in ([parent] if parent else [])
        ]
        return EntityRecord(
            entity_id=entity_id,
            entity_type=kind,
            canonical_name=name,
            canonical_name_norm=name.lower(),
            relations=links,
            **fields,
        )

    entities = [
        record(
            "country/USA",
            "geo.country",
            "United States",
            codes=[CodeRecord(system="iso2", value=iso2, value_norm=iso2.lower())],
        ),
        record("region/Texas", "geo.admin1", "Texas", "country/USA"),
        record("city/Paris_TX", "geo.city", "Paris", "region/Texas"),
        record("city/Paris_FR", "geo.city", "Paris", country_code="FR"),
    ]
    store = MockEntityStore(entities={one.entity_id: one for one in entities})
    runner = single_pack_runner(store=store, pack_id="geo")
    with Resolver(runner=runner, warm=False) as resolver:
        result = resolver.resolve("Paris")
    assert {
        c.entity_id: (c.parent_name, c.parent_country) for c in result.candidates
    } == {
        "city/Paris_TX": ("Texas", "US"),
        "city/Paris_FR": (None, "FR"),
    }
