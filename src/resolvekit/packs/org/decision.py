"""Org decision policy - ambiguity-aware."""

from typing import override

from resolvekit.core.engine.decision import ThresholdDecisionPolicy
from resolvekit.core.engine.tier_utils import derive_candidate_match_tier
from resolvekit.core.explain import TraceSink
from resolvekit.core.model import (
    Candidate,
    ConstraintRole,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.packs.org._acronym import is_acronym_like
from resolvekit.packs.org._donor import agency_donor, context_names_donor

# Decision policy defaults
DEFAULT_CONFIDENCE_THRESHOLD = 0.7
DEFAULT_MIN_GAP = 0.1
ACRONYM_MIN_GAP = 0.15  # Stricter gap for acronym queries
DEFAULT_MAX_CANDIDATES = 5

_EXACT_TIERS = frozenset({MatchTier.EXACT_CODE, MatchTier.EXACT_NAME})
_SEARCH_TIERS = frozenset({MatchTier.FTS, MatchTier.FUZZY, MatchTier.FALLBACK})


class OrgDecisionPolicy(ThresholdDecisionPolicy):
    """Decision policy for org resolution.

    Key differences from geo:
    - Acronym queries require higher gap to resolve
    - Parent org context can break ties
    - A sole exact match beats rivals found only by text search
    - More conservative on ambiguous results
    """

    def __init__(
        self,
        confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
        min_gap: float = DEFAULT_MIN_GAP,
        acronym_min_gap: float = ACRONYM_MIN_GAP,
        max_candidates: int = DEFAULT_MAX_CANDIDATES,
    ):
        super().__init__(
            confidence_threshold=confidence_threshold,
            min_gap=min_gap,
            gap_inclusive=True,
            max_candidates=max_candidates,
        )
        self._acronym_gap = acronym_min_gap
        self._tiebreak_winner_id: str | None = None

    # ------------------------------------------------------------------
    # Hook overrides
    # ------------------------------------------------------------------

    @override
    def _effective_gap(self, query: Query) -> float:
        """Use stricter gap for acronym-like queries."""
        if self._is_acronym_like(query.normalized.original):
            return self._acronym_gap
        return self._min_gap

    @override
    def _tiebreak(
        self,
        candidates: list[Candidate],
        context: ResolutionContext,
        gap: float,
    ) -> Candidate | None:
        """Break a tie by parent org context, then by match tier.

        Parent context: reads outcome.role == ConstraintRole.PARENT_SCOPE and
        stores the winner's entity_id so _resolved_reason
        can emit PARENT_CONTEXT_TIEBREAK.

        Match tier: when exactly one close candidate matched a code or name
        exactly and every other close candidate came only from full-text or
        fuzzy search, the exact match wins. Fuzzy scoring rates a name that
        contains the query as a near-perfect match, so "IsDB" scores 0.85
        against "IsDB Group Science Technology and Innovation" and would
        otherwise tie the bank whose alias is "IsDB". A national OECD agency
        wins this way only when the context names its donor: its names
        ("Government", "Ministry of Foreign Affairs") identify it only within
        that country.
        """
        self._tiebreak_winner_id = None
        top_score = candidates[0].scores.calibrated_score
        close_candidates = [
            c for c in candidates if top_score - c.scores.calibrated_score < gap
        ]

        if context.parent_ids:
            with_parent = [
                c for c in close_candidates if self._has_parent_match(c, context)
            ]
            if len(with_parent) == 1:
                self._tiebreak_winner_id = with_parent[0].entity_id
                return with_parent[0]

        return _sole_exact_match(close_candidates, context)

    @override
    def _resolved_reason(self, top: Candidate) -> ReasonCode:
        """Emit PARENT_CONTEXT_TIEBREAK when tiebreak won; else delegate to base."""
        if self._tiebreak_winner_id == top.entity_id:
            self._tiebreak_winner_id = None  # clear after use
            return ReasonCode.PARENT_CONTEXT_TIEBREAK
        return super()._resolved_reason(top)

    # ------------------------------------------------------------------
    # decide() override: patch acronym-ambiguous reason code
    # ------------------------------------------------------------------

    def decide(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        trace: TraceSink,
    ) -> ResolutionResult:
        """Delegate to base, then fix the AMBIGUOUS reason for acronym queries."""
        result = super().decide(query, context, candidates, trace)

        if (
            result.status == ResolutionStatus.AMBIGUOUS
            and self._is_acronym_like(query.normalized.original)
            and result.reasons == (ReasonCode.AMBIGUOUS_LOW_GAP,)
        ):
            return ResolutionResult(
                status=result.status,
                entity_id=result.entity_id,
                confidence=result.confidence,
                candidates=result.candidates,
                reasons=(ReasonCode.ACRONYM_MATCH_AMBIGUOUS,),
            )

        return result

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _has_parent_match(
        self, candidate: Candidate, context: ResolutionContext
    ) -> bool:
        """Check if candidate has a PARENT_SCOPE constraint that passed."""
        if not context.parent_ids:
            return False
        return any(
            co.role == ConstraintRole.PARENT_SCOPE and co.passed is True
            for co in candidate.constraint_outcomes
        )

    def _is_acronym_like(self, text: str) -> bool:
        return is_acronym_like(text)


def _sole_exact_match(
    candidates: list[Candidate], context: ResolutionContext
) -> Candidate | None:
    """The one exact match among *candidates* when all others are search hits.

    A national OECD agency qualifies only when *context* names its donor.
    """
    tiers = [derive_candidate_match_tier(c) for c in candidates]
    exact = [
        c for c, tier in zip(candidates, tiers, strict=True) if tier in _EXACT_TIERS
    ]
    searched = sum(tier in _SEARCH_TIERS for tier in tiers)
    if len(exact) != 1 or searched != len(candidates) - 1:
        return None
    donor = agency_donor(exact[0].entity_id)
    if (
        donor is not None
        and donor.isalpha()
        and not context_names_donor(donor, context)
    ):
        return None
    return exact[0]
