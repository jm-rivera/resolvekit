"""A NO_MATCH caused by the threshold carries the calibrated confidence."""

from __future__ import annotations

import pytest

from resolvekit.core.engine import PipelineRunner
from resolvekit.core.engine.decision import ThresholdDecisionPolicy
from resolvekit.core.engine.interfaces import CandidateSource
from resolvekit.core.explain import NullTraceSink
from resolvekit.core.model import (
    Candidate,
    CandidateEvidence,
    GenerationContext,
    MatchTier,
    NormalizedText,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionStatus,
    RetrievalSummary,
    ScoreSummary,
)
from tests.conftest import MockEntityStore

# ---------------------------------------------------------------------------
# Helpers shared across all tests in this file
# ---------------------------------------------------------------------------


def _cand(entity_id: str, score: float) -> Candidate:
    """Minimal Candidate with calibrated_score == raw_score == *score*."""
    return Candidate(
        entity_id=entity_id,
        sources=[
            CandidateEvidence(
                entity_id=entity_id,
                source_name="geo_fts",
                raw_score=score,
                match_tier=MatchTier.FTS,
            )
        ],
        retrieval=RetrievalSummary(best_source="geo_fts"),
        scores=ScoreSummary(raw_score=score, calibrated_score=score),
    )


def _query(text: str = "test") -> Query:
    return Query(
        raw_text=text,
        normalized=NormalizedText(original=text, normalized=text.lower()),
    )


def _ctx() -> ResolutionContext:
    return ResolutionContext()


def _trace() -> NullTraceSink:
    return NullTraceSink()


# ---------------------------------------------------------------------------
# 3A: NO_MATCH-by-threshold carries calibrated confidence
# ---------------------------------------------------------------------------


class TestNoMatchBelowThresholdCarriesConfidence:
    """BELOW_CONFIDENCE_THRESHOLD results must include the top calibrated score."""

    def test_near_miss_confidence_equals_top_calibrated_score(self):
        """A near-miss at 0.66 → NO_MATCH with confidence=0.66."""
        policy = ThresholdDecisionPolicy(
            confidence_threshold=0.70, min_gap=0.1, gap_inclusive=True
        )
        candidates = [_cand("country/USA", 0.66)]

        result = policy.decide(_query(), _ctx(), candidates, _trace())

        assert result.status == ResolutionStatus.NO_MATCH
        assert ReasonCode.BELOW_CONFIDENCE_THRESHOLD in result.reasons
        assert result.confidence is not None
        assert abs(result.confidence - 0.66) < 1e-9

    def test_true_no_candidate_confidence_is_none(self):
        """NO_CANDIDATES (empty list) must NOT attach a confidence."""
        policy = ThresholdDecisionPolicy(
            confidence_threshold=0.70, min_gap=0.1, gap_inclusive=True
        )
        result = policy.decide(_query(), _ctx(), [], _trace())

        assert result.status == ResolutionStatus.NO_MATCH
        assert ReasonCode.NO_CANDIDATES in result.reasons
        assert result.confidence is None  # no candidate → nothing to attach

    def test_resolved_result_also_has_confidence(self):
        """Sanity check: RESOLVED results continue to carry confidence."""
        policy = ThresholdDecisionPolicy(
            confidence_threshold=0.70, min_gap=0.1, gap_inclusive=True
        )
        candidates = [_cand("country/USA", 0.90)]
        result = policy.decide(_query(), _ctx(), candidates, _trace())

        assert result.status == ResolutionStatus.RESOLVED
        assert result.confidence is not None
        assert abs(result.confidence - 0.90) < 1e-9

    def test_confidence_on_no_match_is_calibrated_not_raw(self):
        """Attached confidence is the calibrated score (same scale as RESOLVED)."""
        policy = ThresholdDecisionPolicy(
            confidence_threshold=0.80, min_gap=0.1, gap_inclusive=True
        )
        calibrated_score = 0.72
        candidates = [_cand("country/USA", calibrated_score)]

        result = policy.decide(_query(), _ctx(), candidates, _trace())

        assert result.status == ResolutionStatus.NO_MATCH
        assert result.confidence == pytest.approx(calibrated_score)

    def test_multi_candidate_below_threshold_uses_top_score(self):
        """When all candidates are below threshold, top score is attached."""
        policy = ThresholdDecisionPolicy(
            confidence_threshold=0.70, min_gap=0.1, gap_inclusive=True
        )
        # top=0.68, second=0.50 — both below 0.70
        candidates = [
            _cand("country/USA", 0.68),
            _cand("country/GBR", 0.50),
        ]
        result = policy.decide(_query(), _ctx(), candidates, _trace())

        assert result.status == ResolutionStatus.NO_MATCH
        assert ReasonCode.BELOW_CONFIDENCE_THRESHOLD in result.reasons
        assert result.confidence == pytest.approx(0.68)

    def test_no_match_via_runner_carries_confidence(self):
        """End-to-end: PipelineRunner produces NO_MATCH with confidence via decision policy."""

        class LowConfidenceSource(CandidateSource):
            tier = MatchTier.FTS

            @property
            def name(self) -> str:
                return "geo_fts"

            def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
                return [
                    CandidateEvidence(
                        entity_id="country/USA",
                        source_name=self.name,
                        raw_score=0.63,
                        rank=1,
                        match_tier=self.tier,
                    )
                ]

        store = MockEntityStore()
        runner = PipelineRunner(
            trace_sink=NullTraceSink(),
            store=store,
            sources=[LowConfidenceSource()],
            decision_policy=ThresholdDecisionPolicy(
                confidence_threshold=0.70, min_gap=0.1
            ),
        )
        query = Query(
            raw_text="something",
            normalized=NormalizedText(original="something", normalized="something"),
        )
        result = runner.resolve(query, ResolutionContext())

        assert result.status == ResolutionStatus.NO_MATCH
        assert ReasonCode.BELOW_CONFIDENCE_THRESHOLD in result.reasons
        assert result.confidence == pytest.approx(0.63)

    def test_no_candidates_via_runner_confidence_is_none(self):
        """End-to-end: when pipeline finds no candidates, confidence stays None."""

        class EmptySource(CandidateSource):
            tier = MatchTier.FTS

            @property
            def name(self) -> str:
                return "geo_fts"

            def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
                return []

        store = MockEntityStore()
        runner = PipelineRunner(
            trace_sink=NullTraceSink(),
            store=store,
            sources=[EmptySource()],
            decision_policy=ThresholdDecisionPolicy(
                confidence_threshold=0.70, min_gap=0.1
            ),
        )
        query = Query(
            raw_text="nothing",
            normalized=NormalizedText(original="nothing", normalized="nothing"),
        )
        result = runner.resolve(query, ResolutionContext())

        assert result.status == ResolutionStatus.NO_MATCH
        assert ReasonCode.NO_CANDIDATES in result.reasons
        assert result.confidence is None


def test_confidence_threshold_property_on_policy():
    """ThresholdDecisionPolicy.confidence_threshold is readable and settable."""
    policy = ThresholdDecisionPolicy(confidence_threshold=0.70, min_gap=0.1)
    assert policy.confidence_threshold == pytest.approx(0.70)

    policy.confidence_threshold = 0.55
    assert policy.confidence_threshold == pytest.approx(0.55)

    # After lowering, a score that was previously below threshold now resolves.
    candidates = [_cand("country/USA", 0.62)]
    result = policy.decide(_query(), _ctx(), candidates, _trace())
    assert result.status == ResolutionStatus.RESOLVED
