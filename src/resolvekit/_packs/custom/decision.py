"""Decision policy for the custom domain pack."""

from resolvekit._core.engine.decision import ThresholdDecisionPolicy

# Conservative, because names in packs built from user records may be ambiguous.
_SCORE_THRESHOLD = 0.7
_MIN_GAP = 0.1


class CustomDecisionPolicy(ThresholdDecisionPolicy):
    """Threshold-based decision policy for custom entities.

    Uses gap_inclusive=True (``>=``) to match OrgDecisionPolicy semantics.
    No domain-specific early-accept, tiebreak, or acronym logic.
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
