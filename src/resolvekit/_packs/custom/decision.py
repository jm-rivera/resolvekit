"""Decision policy for the custom domain pack."""

from typing import override

from resolvekit._core.engine.decision import ThresholdDecisionPolicy
from resolvekit._core.engine.tier_utils import sole_exact_match
from resolvekit._core.model import Candidate, ReasonCode, ResolutionContext

# Conservative, because names in packs built from user records may be ambiguous.
_SCORE_THRESHOLD = 0.7
_MIN_GAP = 0.1


class CustomDecisionPolicy(ThresholdDecisionPolicy):
    """Threshold-based decision policy for custom entities.

    Uses gap_inclusive=True (``>=``) to match OrgDecisionPolicy semantics.
    A record whose full name or code was typed wins over records found only by text
    search, such as one with a longer name.
    """

    def __init__(
        self,
        score_threshold: float = _SCORE_THRESHOLD,
        min_gap: float = _MIN_GAP,
    ) -> None:
        super().__init__(
            score_threshold=score_threshold,
            min_gap=min_gap,
            gap_inclusive=True,
        )

    @override
    def _tiebreak(
        self,
        candidates: list[Candidate],
        context: ResolutionContext,
        gap: float,
    ) -> tuple[Candidate, ReasonCode] | None:
        top_score = candidates[0].scores.calibrated_score
        winner = sole_exact_match(
            [c for c in candidates if top_score - c.scores.calibrated_score < gap]
        )
        return None if winner is None else (winner, self._resolved_reason(winner))
