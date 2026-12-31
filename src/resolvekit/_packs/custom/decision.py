"""Decision policy for the custom domain pack."""

from typing import override

from resolvekit._core.engine.decision import ThresholdDecisionPolicy
from resolvekit._core.engine.tier_utils import (
    NO_MISSPELT_WORD_SIGNAL,
    is_weak_correction,
    sole_exact_match,
    spelling_correction,
)
from resolvekit._core.model import Candidate, Query, ReasonCode, ResolutionContext
from resolvekit._core.util.name_words import other_word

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
    def _effective_gap(self, query: Query, candidates: list[Candidate]) -> float:
        """Ignore close records that have another word in place of a typed one.

        In a list of similar names, "Hope Communiy Initiative" is close to "Hope Women
        Initiative" too, but only one of them has a misspelt "Communiy". A text whose
        words are all in stored names may be a name that is not stored, and so may one
        with two wrong letters, such as "Arusha" for "Arua". A misspelt part of a name
        can be part of another name.
        """
        gap = super()._effective_gap(query, candidates)
        typed = query.normalized.normalized
        top, *others = candidates
        rivals = [
            c
            for c in others
            if top.scores.calibrated_score - c.scores.calibrated_score < gap
        ]
        correction = spelling_correction(top)
        if (
            correction is not None
            and correction.edits == 1
            and any(other_word(name, typed) is None for name in correction.texts)
            and not any(e.signals.get(NO_MISSPELT_WORD_SIGNAL) for e in top.sources)
            and not is_weak_correction(typed, top)
            and all(is_weak_correction(typed, c) for c in rivals)
        ):
            return 0.0
        return gap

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
