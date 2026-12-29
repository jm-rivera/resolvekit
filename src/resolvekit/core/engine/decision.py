"""Shared threshold-based decision policy base for all domain packs."""

from resolvekit.core.engine.interfaces import DecisionPolicy
from resolvekit.core.engine.tier_utils import (
    DEFAULT_TOP_K_RESULTS,
    build_candidate_summary,
    candidate_reported_tier,
)
from resolvekit.core.explain import TraceSink
from resolvekit.core.explain.helpers import emit_decision
from resolvekit.core.model import (
    Candidate,
    CandidateSummary,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)

# Written by hand because REASON_TO_MATCH_TIER in tier_utils is many-to-one and
# cannot be inverted.
TIER_TO_REASON: dict[MatchTier, ReasonCode] = {
    MatchTier.EXACT_CODE: ReasonCode.EXACT_CODE_MATCH,
    MatchTier.EXACT_NAME: ReasonCode.EXACT_NAME_MATCH,
    MatchTier.ACRONYM: ReasonCode.ACRONYM_MATCH,
    MatchTier.FUZZY: ReasonCode.FUZZY_MATCH,
    MatchTier.FTS: ReasonCode.FTS_MATCH,
    MatchTier.SUGGESTED: ReasonCode.MATCHER_SUGGESTION,
    MatchTier.FALLBACK: ReasonCode.FTS_MATCH,
}


class ThresholdDecisionPolicy(DecisionPolicy):
    """Parametrized threshold-and-gap decision policy.

    Subclasses override hooks to inject domain-specific behaviour without
    duplicating the threshold/gap dispatch loop.

    Args:
        confidence_threshold: Minimum calibrated score to consider RESOLVED.
        min_gap: Minimum gap between top-1 and top-2 scores to consider a
            clear winner.
        gap_inclusive: When True, the clear-winner branch uses ``>=``; the
            ambiguous branch uses ``<``.  When False, the resolve branch
            uses ``>`` (strict) and the ambiguous branch uses ``<=``.
        max_candidates: Maximum number of candidate summaries to include in
            the returned result.
    """

    def __init__(
        self,
        *,
        confidence_threshold: float,
        min_gap: float,
        gap_inclusive: bool = False,
        max_candidates: int = DEFAULT_TOP_K_RESULTS,
    ) -> None:
        self._confidence_threshold = confidence_threshold
        self._min_gap = min_gap
        self._gap_inclusive = gap_inclusive
        self._max_candidates = max_candidates

    def decide(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        trace: TraceSink,
    ) -> ResolutionResult:
        """Make the final resolution decision.

        Decision flow:

        1. No candidates gives NO_MATCH with NO_CANDIDATES.
        2. Candidates are sorted by calibrated score, highest first.
        3. A reason from ``_early_accept`` gives RESOLVED.
        4. A top score below the threshold gives NO_MATCH with
           BELOW_CONFIDENCE_THRESHOLD.
        5. A single candidate, or a clear gap over the second, gives RESOLVED with
           the reason from ``_resolved_reason``. A clear gap is at least the
           effective gap when ``gap_inclusive``, and larger than it otherwise.
        6. Otherwise a winner from ``_tiebreak`` gives RESOLVED, and no winner
           gives AMBIGUOUS.
        """
        if not candidates:
            return ResolutionResult(
                status=ResolutionStatus.NO_MATCH,
                reasons=(ReasonCode.NO_CANDIDATES,),
            )

        candidates = sorted(
            candidates, key=lambda c: c.scores.calibrated_score, reverse=True
        )
        top = candidates[0]
        top_score = top.scores.calibrated_score

        early_reason = self._early_accept(top, candidates)
        if early_reason is not None:
            result = self._make_resolved(top, candidates, early_reason)
            emit_decision(trace, result.status, reason=early_reason)
            return result

        # The score tells a near miss apart from a query with no candidates.
        if top_score < self._confidence_threshold:
            result = ResolutionResult(
                status=ResolutionStatus.NO_MATCH,
                confidence=top_score,
                candidates=self._make_summaries(candidates),
                reasons=(ReasonCode.BELOW_CONFIDENCE_THRESHOLD,),
            )
            emit_decision(trace, result.status)
            return result

        effective_gap = self._effective_gap(query, candidates)
        if len(candidates) == 1:
            has_clear_winner = True
        else:
            gap = top_score - candidates[1].scores.calibrated_score
            if self._gap_inclusive:
                has_clear_winner = gap >= effective_gap
            else:
                has_clear_winner = gap > effective_gap

        if not has_clear_winner:
            tiebreak = self._tiebreak(candidates, context, effective_gap)
            if tiebreak is not None:
                winner, reason = tiebreak
                result = self._make_resolved(winner, candidates, reason)
                emit_decision(trace, result.status)
                return result

            result = ResolutionResult(
                status=ResolutionStatus.AMBIGUOUS,
                candidates=self._make_summaries(candidates),
                reasons=(ReasonCode.AMBIGUOUS_LOW_GAP,),
            )
            emit_decision(trace, result.status)
            return result

        result = self._make_resolved(top, candidates, self._resolved_reason(top))
        emit_decision(trace, result.status)
        return result

    @property
    def early_accept_description(self) -> str | None:
        """Describe any decision rule applied before the ordinary threshold."""
        return None

    @property
    def confidence_threshold(self) -> float:
        """Minimum calibrated score for a RESOLVED result.

        Scores below this value produce NO_MATCH with the calibrated score
        attached so callers can distinguish near-misses from true no-candidates.
        """
        return self._confidence_threshold

    @confidence_threshold.setter
    def confidence_threshold(self, value: float) -> None:
        """Override the confidence threshold after construction.

        Args:
            value: New threshold in [0, 1].
        """
        self._confidence_threshold = value

    def _early_accept(
        self, top: Candidate, all_candidates: list[Candidate]
    ) -> ReasonCode | None:
        """Return a ReasonCode for an immediate RESOLVED, or None to continue.

        Override for domain rules, such as an exact code match in geo.
        """
        return None

    def _effective_gap(self, query: Query, candidates: list[Candidate]) -> float:
        """Return the effective gap threshold for this query.

        Override to adjust the gap for the query or the candidates.
        """
        return self._min_gap

    def _tiebreak(
        self,
        candidates: list[Candidate],
        context: ResolutionContext,
        gap: float,
    ) -> tuple[Candidate, ReasonCode] | None:
        """Return the winner and its reason when a tie can be broken.

        Override to break ties with context, such as a parent organization.
        """
        return None

    def _resolved_reason(self, top: Candidate) -> ReasonCode:
        """Return the reason for the tier that the winner reports."""
        return TIER_TO_REASON[candidate_reported_tier(top)]

    def _make_resolved(
        self,
        top: Candidate,
        all_candidates: list[Candidate],
        reason: ReasonCode,
    ) -> ResolutionResult:
        return ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id=top.entity_id,
            confidence=top.scores.calibrated_score,
            candidates=self._make_summaries(all_candidates),
            reasons=(reason,),
        )

    def _make_summaries(
        self, candidates: list[Candidate]
    ) -> tuple[CandidateSummary, ...]:
        return tuple(
            build_candidate_summary(c) for c in candidates[: self._max_candidates]
        )
