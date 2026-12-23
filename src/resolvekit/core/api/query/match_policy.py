"""Rules for the matches a caller accepts, applied after the decision."""

from __future__ import annotations

import difflib
import warnings
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from resolvekit.capabilities._declarations import preferred_types
from resolvekit.core.api.output_spec import _Unset
from resolvekit.core.engine.multi_runner import MAX_RESULT_CANDIDATES
from resolvekit.core.engine.tier_utils import EXACT_TIERS, match_tier_rank
from resolvekit.core.model import (
    CandidateSummary,
    EntityRecord,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.model.min_tier import (
    MinTier,
    reaches_tier,
    weakest_accepted,
    winning_match,
)

type _GetEntity = Callable[[str | None, str], EntityRecord | None]
# Omitted follows the resolver's PreferTypes, and None leaves ties unbroken.
type TypePreference = str | Collection[str] | None | _Unset

_PACKAGE = str(Path(__file__).parents[3])


@dataclass(frozen=True, slots=True)
class MatchPolicy:
    """The ``min_tier`` and type preference of one call, validated.

    Attributes:
        weakest: The weakest tier that still counts as a match, or None for any.
        preferred: Entity types that break a tie between exact matches, each with
            the pack whose candidates it applies to, or None for every pack.
    """

    weakest: MatchTier | None
    preferred: frozenset[tuple[str | None, str]]

    def apply(
        self, result: ResolutionResult, *, get_entity: _GetEntity
    ) -> ResolutionResult:
        """Return *result*, or a changed copy when a rule applies to it.

        Args:
            result: The decision reached without this policy.
            get_entity: Reads a record by pack and entity ID, for candidates that
                do not carry their type.
        """
        if self.preferred and result.is_ambiguous:
            result = self._break_tie(result, get_entity)
        if self.weakest is not None and result.status is not ResolutionStatus.ERROR:
            result = self._enforce_tier(result)
        return result

    # ------------------------------------------------------------------
    # prefer_types
    # ------------------------------------------------------------------

    def _break_tie(
        self, result: ResolutionResult, get_entity: _GetEntity
    ) -> ResolutionResult:
        """Resolve to the only exact match of a preferred type, if there is one."""
        if ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons:
            return result  # A second preferred match may not have been found.
        if ReasonCode.MATCHER_CONFLICT in result.reasons:
            return result  # An entity type does not show which answer is right.
        exact = result._explicit_candidates or (
            *(
                c
                for c in result.candidates
                if c.match_tier in EXACT_TIERS and not c.is_spelling_correction
            ),
            *result._unlisted_exact,
        )
        winners = [
            c
            for c in (_described(c, get_entity) for c in exact)
            if self._is_preferred(c.pack_id or result.pack_id, c.entity_type)
        ]
        if len(winners) != 1:
            return result
        winner = winners[0]
        listed = any(
            (c.pack_id, c.entity_id) == (winner.pack_id, winner.entity_id)
            for c in result.candidates
        )
        resolved = result.model_copy(
            update={
                "status": ResolutionStatus.RESOLVED,
                "entity_id": winner.entity_id,
                "confidence": winner.confidence,
                "pack_id": winner.pack_id or result.pack_id,
                "match_tier": winner.match_tier or MatchTier.EXACT_CODE,
                "is_spelling_correction": False,
                "candidates": result.candidates
                if listed
                else (winner, *result.candidates)[:MAX_RESULT_CANDIDATES],
                "reasons": (ReasonCode.TYPE_PREFERENCE_TIEBREAK,),
                "refinement_hints": (),
            }
        )
        resolved._explicit_candidates = ()
        resolved._unlisted_exact = ()
        return resolved

    def _is_preferred(self, pack_id: str | None, entity_type: str | None) -> bool:
        return entity_type is not None and any(
            entity_type == kind or entity_type.startswith(f"{kind}.")
            for scope, kind in self.preferred
            if scope is None or scope == pack_id
        )

    # ------------------------------------------------------------------
    # min_tier
    # ------------------------------------------------------------------

    def _accepts(self, match: ResolutionResult | CandidateSummary) -> bool:
        """Whether a match reaches the tier without a spelling correction."""
        return reaches_tier(match, self.weakest)

    def _enforce_tier(self, result: ResolutionResult) -> ResolutionResult:
        """Drop every match below the tier, abstaining when the winner is one.

        A dropped winner never hands over to a runner-up: what is left is
        reported as ambiguous.
        """
        if result._explicit_candidates:
            return result  # Each one owns the code the caller asked for.
        kept = tuple(c for c in result.candidates if self._accepts(c))
        accepted = result.is_resolved and self._accepts(winning_match(result))
        missed = result.status is ResolutionStatus.NO_MATCH
        # Whether something is left to choose from, seen or not.
        open_ended = bool(kept) or self._could_hide_match(result)
        if len(kept) == len(result.candidates) and (
            accepted or missed or (result.is_ambiguous and open_ended)
        ):
            return result
        update: dict[str, Any] = {"candidates": kept}
        if accepted:
            return result.model_copy(update=update)

        update |= {
            "match_tier": max(
                (c.match_tier for c in kept), key=match_tier_rank, default=None
            ),
            "is_spelling_correction": False,
        }
        if not kept:
            update["refinement_hints"] = ()
        if missed:
            # The confidence of a near miss describes its first candidate.
            if kept[:1] != result.candidates[:1]:
                update["confidence"] = None
            return result.model_copy(update=update)

        update |= {"entity_id": None, "confidence": None}
        if open_ended:
            update["status"] = ResolutionStatus.AMBIGUOUS
        else:
            update |= {"status": ResolutionStatus.NO_MATCH, "pack_id": None}
        if result.is_resolved or not open_ended:
            update["reasons"] = (ReasonCode.BELOW_MIN_TIER,)
        return result.model_copy(update=update)

    def _could_hide_match(self, result: ResolutionResult) -> bool:
        """Whether a match the tier would accept is missing from the candidates."""
        if result._unlisted_exact:
            return True
        return ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons and (
            match_tier_rank(result._incomplete_tier or MatchTier.EXACT_CODE)
            >= match_tier_rank(self.weakest)
        )


def _described(candidate: CandidateSummary, get_entity: _GetEntity) -> CandidateSummary:
    """Fill in the name and type of a candidate that does not carry them."""
    if candidate.entity_type is not None:
        return candidate
    entity = get_entity(candidate.pack_id, candidate.entity_id)
    if entity is None:
        return candidate
    return candidate.model_copy(
        update={
            "canonical_name": entity.canonical_name,
            "entity_type": entity.entity_type,
        }
    )


def match_policy_options(
    min_tier: MinTier | None,
    prefer_types: TypePreference,
    *,
    default: Collection[tuple[str, str]] = (),
) -> dict[str, Any]:
    """Validate both arguments and return them as internal call options.

    The mapping is empty when no rule applies, so that an ordinary call is
    unchanged for subclasses that override an internal step.

    Args:
        min_tier: The weakest kind of match to accept.
        prefer_types: The preference of this call.
        default: The resolver's preference, as pairs of a pack and a type. It
            applies when ``prefer_types`` is omitted.

    Raises:
        ValueError: If ``min_tier`` is not a known tier, or ``prefer_types`` is
            empty or holds an empty name.
        TypeError: If ``prefer_types`` is not a string or collection of strings.
    """
    preferred: frozenset[tuple[str | None, str]] = frozenset()
    if isinstance(prefer_types, _Unset):
        preferred = frozenset(default)
    elif prefer_types is not None:
        preferred = frozenset((None, kind) for kind in preferred_types(prefer_types))
    if min_tier is None and not preferred:
        return {}
    weakest = weakest_accepted(min_tier)
    return {"policy": MatchPolicy(weakest, preferred)}


def warn_unknown_types(
    preferred: Collection[str], *, available: frozenset[str], name: str
) -> None:
    """Warn about preferred types that no loaded module has, since they do nothing."""
    for kind in sorted(preferred):
        if any(known == kind or known.startswith(f"{kind}.") for known in available):
            continue
        message = f"{name}: no loaded module has the type {kind!r}"
        if close := difflib.get_close_matches(kind, sorted(available), n=1):
            message += f"; did you mean {close[0]!r}?"
        warnings.warn(message, UserWarning, skip_file_prefixes=(_PACKAGE,))
