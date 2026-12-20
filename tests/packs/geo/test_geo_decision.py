"""Characterization tests for GeoDecisionPolicy reason-code derivation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from resolvekit.core.explain import NullTraceSink
from resolvekit.core.model import (
    Candidate,
    NormalizedText,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionStatus,
)
from resolvekit.packs.geo.decision import GeoDecisionPolicy
from resolvekit.packs.geo.features import GeoFeaturesV1


def _fuzzy_candidate(entity_id: str = "geo/X", score: float = 0.85):
    from resolvekit.core.model import (
        Candidate,
        CandidateEvidence,
        MatchTier,
        RetrievalSummary,
        ScoreSummary,
    )

    return Candidate(
        entity_id=entity_id,
        sources=[
            CandidateEvidence(
                entity_id=entity_id,
                source_name="geo_fuzzy_retrieval",
                raw_score=score,
                match_tier=MatchTier.FUZZY,
            )
        ],
        retrieval=RetrievalSummary(best_source="geo_fuzzy_retrieval"),
        scores=ScoreSummary(raw_score=score, calibrated_score=score),
    )


class TestGeoResolvedReason:
    """Pin reason-code derivation for the FUZZY tier on current HEAD."""

    def test_fuzzy_tier_win_returns_fuzzy_match(self) -> None:
        """FUZZY evidence resolves to FUZZY_MATCH via the base tier-map."""
        from resolvekit.core.explain import NullTraceSink
        from resolvekit.core.model import (
            NormalizedText,
            Query,
            ReasonCode,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit.packs.geo.decision import GeoDecisionPolicy

        policy = GeoDecisionPolicy()
        query = Query(
            raw_text="springfeld",
            normalized=NormalizedText(original="springfeld", normalized="springfeld"),
        )
        result = policy.decide(
            query, ResolutionContext(), [_fuzzy_candidate()], NullTraceSink()
        )

        assert result.status == ResolutionStatus.RESOLVED
        assert result.reasons == (ReasonCode.FUZZY_MATCH,)

    def test_geo_fuzzy_reranker_source_returns_fuzzy_match(self) -> None:
        """Both geo fuzzy sources (geo_fuzzy and geo_fuzzy_retrieval) report FUZZY_MATCH."""
        from resolvekit.core.explain import NullTraceSink
        from resolvekit.core.model import (
            Candidate,
            CandidateEvidence,
            MatchTier,
            NormalizedText,
            Query,
            ReasonCode,
            ResolutionContext,
            ResolutionStatus,
            RetrievalSummary,
            ScoreSummary,
        )
        from resolvekit.packs.geo.decision import GeoDecisionPolicy

        score = 0.85
        entity_id = "geo/X"
        candidate = Candidate(
            entity_id=entity_id,
            sources=[
                CandidateEvidence(
                    entity_id=entity_id,
                    source_name="geo_fuzzy",
                    raw_score=score,
                    match_tier=MatchTier.FUZZY,
                )
            ],
            retrieval=RetrievalSummary(best_source="geo_fuzzy"),
            scores=ScoreSummary(raw_score=score, calibrated_score=score),
        )
        policy = GeoDecisionPolicy()
        query = Query(
            raw_text="springfeld",
            normalized=NormalizedText(original="springfeld", normalized="springfeld"),
        )
        result = policy.decide(query, ResolutionContext(), [candidate], NullTraceSink())

        assert result.status == ResolutionStatus.RESOLVED
        assert result.reasons == (ReasonCode.FUZZY_MATCH,)

    def test_fuzzy_tier_win_is_resolved(self) -> None:
        """Sanity: FUZZY-tier single candidate reaches RESOLVED with the expected entity_id."""
        from resolvekit.core.explain import NullTraceSink
        from resolvekit.core.model import (
            NormalizedText,
            Query,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit.packs.geo.decision import GeoDecisionPolicy

        policy = GeoDecisionPolicy()
        query = Query(
            raw_text="springfeld",
            normalized=NormalizedText(original="springfeld", normalized="springfeld"),
        )
        candidate = _fuzzy_candidate(entity_id="geo/Springfield_IL")
        result = policy.decide(query, ResolutionContext(), [candidate], NullTraceSink())

        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "geo/Springfield_IL"


def test_overlapping_geo_tiers_keep_their_own_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = GeoDecisionPolicy()
    city_entered, release_city = Event(), Event()
    original_early_accept = policy._early_accept

    def pause_city(top: Candidate, candidates: list[Candidate]) -> ReasonCode | None:
        if top.entity_id == "city/first":
            city_entered.set()
            assert release_city.wait(5)
        return original_early_accept(top, candidates)

    monkeypatch.setattr(policy, "_early_accept", pause_city)

    def decide(tier: str, rank: float) -> ResolutionStatus:
        candidates = [
            _fuzzy_candidate(f"{tier}/first", 0.90),
            _fuzzy_candidate(f"{tier}/second", 0.85),
        ]
        for candidate in candidates:
            candidate.features = GeoFeaturesV1(hierarchy_rank=rank)
        query = Query(
            raw_text=tier, normalized=NormalizedText(original=tier, normalized=tier)
        )
        return policy.decide(
            query, ResolutionContext(), candidates, NullTraceSink()
        ).status

    with ThreadPoolExecutor(max_workers=1) as pool:
        city = pool.submit(decide, "city", 0.70)
        try:
            assert city_entered.wait(5)
            assert decide("country", 0.85) == ResolutionStatus.AMBIGUOUS
        finally:
            release_city.set()
        assert city.result(timeout=5) == ResolutionStatus.RESOLVED

    assert decide("country", 0.85) == ResolutionStatus.AMBIGUOUS


def test_overlapping_geo_decisions_keep_their_own_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = GeoDecisionPolicy()
    tiebreak_complete, release = Event(), Event()
    original_tiebreak = policy._tiebreak

    def pause_tiebreak(
        candidates: list[Candidate], context: ResolutionContext, gap: float
    ) -> tuple[Candidate, ReasonCode] | None:
        tiebreak = original_tiebreak(candidates, context, gap)
        tiebreak_complete.set()
        assert release.wait(5)
        return tiebreak

    monkeypatch.setattr(policy, "_tiebreak", pause_tiebreak)
    top = _fuzzy_candidate("geo/continent", 0.90)
    top.features = GeoFeaturesV1(hierarchy_rank=1.0)
    rival = _fuzzy_candidate("geo/region", 0.85)
    rival.features = GeoFeaturesV1(hierarchy_rank=0.75)
    query = Query(
        raw_text="Antarctica",
        normalized=NormalizedText(original="Antarctica", normalized="antarctica"),
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        tied = pool.submit(
            policy.decide, query, ResolutionContext(), [top, rival], NullTraceSink()
        )
        try:
            assert tiebreak_complete.wait(5)
            direct = policy.decide(query, ResolutionContext(), [top], NullTraceSink())
            assert direct.reasons == (ReasonCode.FUZZY_MATCH,)
        finally:
            release.set()
        assert tied.result(timeout=5).reasons == (
            ReasonCode.HIERARCHY_PREFERENCE_TIEBREAK,
        )
