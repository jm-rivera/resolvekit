"""What became of a row of ``bulk()``, and how its entity was matched."""

from __future__ import annotations

from dataclasses import dataclass

from resolvekit._core.model.min_tier import winning_candidate, winning_match
from resolvekit._core.model.result import ResolutionResult

# The outputs that describe the match and not the entity, with their types. A code or
# attribute of the same name in the loaded data replaces them.
MATCH_OUTPUTS: dict[str, type] = {
    "entity_id": str,
    "status": str,
    "score": float,
    "match_tier": str,
    "is_spelling_correction": bool,
}


@dataclass(frozen=True, slots=True)
class MatchOutput:
    """One of ``MATCH_OUTPUTS``, as an output of ``add_columns()``."""

    raw: str


def was_asked(decision: ResolutionResult) -> bool:
    """Whether a row has text whose entity nobody has settled as none."""
    if decision.is_resolved:
        return True
    if decision._explanation_source == "missing_input" or decision._is_overruled:
        return False
    return decision.query_text is None or decision.query_text.strip() != ""


def is_corrected(result: ResolutionResult) -> bool:
    """Whether a row was resolved by correcting the spelling of its text."""
    return result.is_resolved and winning_match(result).is_spelling_correction


def matched_tier(result: ResolutionResult) -> str | None:
    """Return the kind of match of a resolved row, or None for another row."""
    tier = winning_match(result).match_tier if result.is_resolved else None
    return tier.value if tier is not None else None


def matched_score(result: ResolutionResult) -> float | None:
    """Return the score of a resolved row.

    A row that ``on_ambiguous="best"`` settled has the score of its candidate.
    """
    if result.score is not None:
        return result.score
    winner = winning_candidate(result)
    return winner.score if winner is not None else None
