"""The rule that prefers a group when a name fits a group and something else."""

from resolvekit._core.engine.tier_utils import is_exact, reported_tier
from resolvekit._core.model import (
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)


def apply_group_preference_tiebreak(result: ResolutionResult) -> ResolutionResult:
    """Promote a unique top-2 group candidate from AMBIGUOUS to RESOLVED.

    Fires only when result.is_ambiguous and one published group is among the top 2
    candidates. Two packs can each have a record with its ID. A candidate that was
    refused as a weak spelling correction or as a partial name cannot be promoted.
    Neither can a group that only resembles the text when the other candidate has it as
    its name or code: "Nanto" is not NATO. Nothing is promoted over a record to which the
    caller gave the name.
    """
    if not result.is_ambiguous or len(result.candidates) < 2:
        return result
    # Imported here, because most queries need no group.
    from resolvekit._core.groups import is_published_group

    top_two = result.candidates[:2]
    groups = [one for one in top_two if is_published_group(one.entity_id)]
    if len({one.entity_id for one in groups}) != 1:
        return result
    winner = groups[0]
    if not is_exact(winner) and any(map(is_exact, top_two)):
        return result
    if result._own_named - {winner.entity_id}:
        return result
    return result.model_copy(
        update={
            "status": ResolutionStatus.RESOLVED,
            "entity_id": winner.entity_id,
            "score": winner.score,
            "pack_id": winner.pack_id,
            "candidates_complete": True,
            # The preference decided this result, so no match tier explains
            # it, but a correction is always reported as fuzzy.
            "match_tier": reported_tier(None, corrected=winner.is_spelling_correction),
            "is_spelling_correction": winner.is_spelling_correction,
            "reasons": (ReasonCode.GROUP_PREFERENCE_TIEBREAK,),
        }
    )
