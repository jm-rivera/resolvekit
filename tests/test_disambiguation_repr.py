"""Tests that an ambiguous result shows where each candidate is."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from resolvekit._core.model.result import (
    CandidateSummary,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)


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


class TestTwoLevelEnrichmentParentName:
    """With city, region, and country levels, parent_name is the region.

    parent_country is the ISO 2 code of the country.
    """

    def _make_mock_entity(
        self,
        *,
        iso2: str | None = None,
        canonical_name: str = "",
        relations: list | None = None,
        attributes: dict | None = None,
    ) -> MagicMock:
        """Build a lightweight mock standing in for an EntityRecord."""
        entity = MagicMock()
        entity.iso2 = iso2
        entity.canonical_name = canonical_name
        entity.attributes = attributes or {}
        entity.country_code = None
        entity.relations = relations or []
        return entity

    def _make_mock_relation(self, relation_type: str, target_id: str) -> MagicMock:
        rel = MagicMock()
        rel.relation_type = relation_type
        rel.target_id = target_id
        return rel

    def test_two_level_parent_name_is_region_not_country(self) -> None:
        from resolvekit._core.engine.enrichment import ResultEnricher
        from resolvekit._core.model.result import CandidateSummary

        texas = self._make_mock_entity(
            iso2=None,
            canonical_name="Texas",
            relations=[self._make_mock_relation("contained_in", "country/USA")],
        )
        usa = self._make_mock_entity(iso2="US", canonical_name="United States")

        store = MagicMock()
        store.get_entity.side_effect = {
            "region/Texas": texas,
            "country/USA": usa,
        }.get

        paris_tx_entity = self._make_mock_entity(
            iso2=None,
            canonical_name="Paris",
            relations=[self._make_mock_relation("contained_in", "region/Texas")],
        )

        enricher = ResultEnricher.__new__(ResultEnricher)
        enricher._find_parent = store.get_entity  # type: ignore[attr-defined]

        summary = CandidateSummary(entity_id="city/Paris_TX", score=0.85)
        entities = {"city/Paris_TX": paris_tx_entity}

        result = enricher._resolve_parent_context((summary,), entities)
        parent_name, parent_country = result["city/Paris_TX"]

        assert parent_country == "US", "parent_country must be the country ISO-2 code"
        assert parent_name == "Texas", (
            "parent_name must be the direct container (region), not the country"
        )

    def test_subdivision_iso2_is_normalized_to_alpha2(self) -> None:
        # A grandparent iso2 can be a subdivision code such as "US-VT".
        # parent_country must then be "US".
        from resolvekit._core.engine.enrichment import ResultEnricher
        from resolvekit._core.model.result import CandidateSummary

        vermont = self._make_mock_entity(
            iso2=None,
            canonical_name="Vermont",
            relations=[self._make_mock_relation("contained_in", "country/USA")],
        )
        usa = self._make_mock_entity(iso2="US-VT", canonical_name="United States")

        store = MagicMock()
        store.get_entity.side_effect = {
            "region/Vermont": vermont,
            "country/USA": usa,
        }.get

        springfield_vt = self._make_mock_entity(
            iso2=None,
            canonical_name="Springfield",
            relations=[self._make_mock_relation("contained_in", "region/Vermont")],
        )

        enricher = ResultEnricher.__new__(ResultEnricher)
        enricher._find_parent = store.get_entity  # type: ignore[attr-defined]

        summary = CandidateSummary(entity_id="city/Springfield_VT", score=0.85)
        entities = {"city/Springfield_VT": springfield_vt}

        result = enricher._resolve_parent_context((summary,), entities)
        parent_name, parent_country = result["city/Springfield_VT"]

        assert parent_country == "US", (
            f"Expected 'US' after normalizing subdivision iso2; got {parent_country!r}"
        )
        assert "-" not in (parent_country or ""), (
            "parent_country must never contain a hyphen (subdivision code leaked)"
        )
        assert parent_name == "Vermont"
