"""The rule that prefers a group when a name fits a group and something else."""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._core.engine.tier_utils import is_exact, reported_tier
from resolvekit._core.model import (
    CandidateSummary,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)

if TYPE_CHECKING:
    from resolvekit._core.engine.interfaces import ResolverBackend


class GroupAPI:
    """Applies the rule with the group types that each pack declares.

    Args:
        runner: Backend that knows the group types of its packs.
    """

    def __init__(self, *, runner: ResolverBackend) -> None:
        self._runner = runner

    def apply_group_preference_tiebreak(
        self, result: ResolutionResult
    ) -> ResolutionResult:
        """Promote a unique top-2 group candidate from AMBIGUOUS to RESOLVED.

        Fires only when result.is_ambiguous, the top 2 candidates contain
        exactly one entity whose type is in its pack's group_entity_types,
        and that group candidate is at rank 1 or 2. A candidate that was refused as a
        weak spelling correction or as a partial name cannot be promoted. Neither can
        a group that only resembles the text when the other candidate has it as its
        name or code: "Nanto" is not NATO.
        """
        if (
            not result.is_ambiguous
            or ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons
        ):
            return result
        if len(result.candidates) < 2:
            return result
        top_two = result.candidates[:2]
        group_typed: list[CandidateSummary] = []
        for cand in top_two:
            if cand.pack_id is None or cand.entity_type is None:
                continue
            pack_types = self._runner.get_pack_group_types(pack_id=cand.pack_id)
            if cand.entity_type in pack_types:
                group_typed.append(cand)
        if len(group_typed) != 1:
            return result
        winner = group_typed[0]
        if winner.entity_id in result._rejected_ids:
            return result
        if not is_exact(winner) and any(map(is_exact, top_two)):
            return result
        return result.model_copy(
            update={
                "status": ResolutionStatus.RESOLVED,
                "entity_id": winner.entity_id,
                "score": winner.score,
                "pack_id": winner.pack_id,
                # The preference decided this result, so no match tier explains
                # it, but a correction is always reported as fuzzy.
                "match_tier": reported_tier(
                    None, corrected=winner.is_spelling_correction
                ),
                "is_spelling_correction": winner.is_spelling_correction,
                "reasons": (ReasonCode.GROUP_PREFERENCE_TIEBREAK,),
            }
        )
