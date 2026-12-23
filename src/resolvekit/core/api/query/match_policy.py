"""Per-call rules for the matches a caller accepts, applied after the decision."""

from __future__ import annotations

import difflib
import os
import warnings
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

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

type _GetEntity = Callable[[str | None, str], EntityRecord | None]
type MinTier = Literal["exact", "acronym", "fts"]

_PACKAGE_DIR = str(Path(__file__).parents[3]) + os.sep

_WEAKEST_ACCEPTED: dict[str, MatchTier] = {
    "exact": MatchTier.EXACT_NAME,
    "acronym": MatchTier.ACRONYM,
    "fts": MatchTier.FTS,
}


@dataclass(frozen=True, slots=True)
class MatchPolicy:
    """The caller's ``min_tier`` and ``prefer_types``, validated.

    Attributes:
        weakest: The weakest tier that still counts as a match, or None for any.
        preferred: Entity types that break a tie between exact matches.
    """

    weakest: MatchTier | None
    preferred: frozenset[str]

    def apply(
        self, result: ResolutionResult, *, get_entity: _GetEntity
    ) -> ResolutionResult:
        """Return *result*, or a changed copy when a rule applies to it.

        Args:
            result: The decision reached without this policy.
            get_entity: Reads a record by pack and entity ID, for candidates that
                do not carry their type.
        """
        decided = self._decide(result, get_entity)
        if result._before_yield is None:
            return decided
        # A place in capitals yielded to a match in another domain. It does so
        # only for a match these rules accept.
        place = result._before_yield.model_copy(
            update={"query_text": result.query_text}
        )
        place._pack_failures = result._pack_failures
        other = self._decide(place, get_entity)
        if not self._accepts(_winner(result)) or self._prefers(
            other, over=decided, get_entity=get_entity
        ):
            return other
        return decided

    def _decide(
        self, result: ResolutionResult, get_entity: _GetEntity
    ) -> ResolutionResult:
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
        exact = result._explicit_candidates or (
            *filter(_is_exact, result.candidates),
            *result._unlisted_exact,
        )
        winners = [
            c
            for c in (_described(c, get_entity) for c in exact)
            if self._is_preferred(c.entity_type)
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

    def _prefers(
        self, other: ResolutionResult, *, over: ResolutionResult, get_entity: _GetEntity
    ) -> bool:
        """Whether a preferred type is a reason to answer *other* and not *over*."""

        def preferred(match: ResolutionResult | CandidateSummary) -> bool:
            if match.entity_id is None:
                return False
            entity = get_entity(match.pack_id, match.entity_id)
            return entity is not None and self._is_preferred(entity.entity_type)

        if not self.preferred or preferred(over):
            return False
        if other.is_resolved:
            return preferred(other)
        return over.is_resolved and any(
            map(preferred, filter(_is_exact, other.candidates))
        )

    def _is_preferred(self, entity_type: str | None) -> bool:
        return entity_type is not None and any(
            entity_type == kind or entity_type.startswith(f"{kind}.")
            for kind in self.preferred
        )

    # ------------------------------------------------------------------
    # min_tier
    # ------------------------------------------------------------------

    def _accepts(self, match: ResolutionResult | CandidateSummary) -> bool:
        """Whether a match reaches the tier without a spelling correction."""
        return not match.is_spelling_correction and match_tier_rank(
            match.match_tier
        ) >= match_tier_rank(self.weakest)

    def _enforce_tier(self, result: ResolutionResult) -> ResolutionResult:
        """Drop every match below the tier, abstaining when the winner is one.

        A dropped winner never hands over to a runner-up: what is left is
        reported as ambiguous.
        """
        if result._explicit_candidates:
            return result  # Each one owns the code the caller asked for.
        kept = tuple(c for c in result.candidates if self._accepts(c))
        accepted = result.is_resolved and self._accepts(_winner(result))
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


def _is_exact(candidate: CandidateSummary) -> bool:
    return candidate.match_tier in EXACT_TIERS and not candidate.is_spelling_correction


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


def _winner(result: ResolutionResult) -> ResolutionResult | CandidateSummary:
    """The part of a resolved result that says how its entity was matched.

    A tie broken in favour of a group carries no tier of its own.
    """
    if result.match_tier is not None:
        return result
    return next(
        (
            c
            for c in result.candidates
            if c.entity_id == result.entity_id
            and (c.pack_id is None or c.pack_id == result.pack_id)
        ),
        result,
    )


def match_policy_options(
    min_tier: MinTier | None, prefer_types: str | Collection[str] | None
) -> dict[str, Any]:
    """Validate both arguments and return them as internal call options.

    The mapping is empty when neither is set, so that an ordinary call is
    unchanged for subclasses that override an internal step.

    Raises:
        ValueError: If ``min_tier`` is not a known tier, or ``prefer_types`` is
            empty or holds an empty name.
        TypeError: If ``prefer_types`` is not a string or collection of strings.
    """
    if min_tier is None and prefer_types is None:
        return {}
    weakest = None
    if min_tier is not None:
        weakest = _WEAKEST_ACCEPTED.get(min_tier) if isinstance(min_tier, str) else None
        if weakest is None:
            raise ValueError(_min_tier_error(min_tier))
    return {"policy": MatchPolicy(weakest, _preferred_types(prefer_types))}


def warn_unknown_types(
    kinds: frozenset[str],
    *,
    available: frozenset[str],
    argument: str = "prefer_types",
    allow_prefix: bool = True,
    catalogue: Callable[[], Mapping[str, str]] = dict,
) -> None:
    """Warn about types that no loaded module has.

    Args:
        kinds: The entity types the caller passed.
        available: The entity types of the loaded modules.
        argument: The argument to name in the warning.
        allow_prefix: Whether a type such as ``"org"`` covers its subtypes.
        catalogue: Returns a module ID for each type in the catalogue. Called
            only for an unknown type.
    """
    for kind in sorted(kinds):
        if kind in available or (
            allow_prefix and any(known.startswith(f"{kind}.") for known in available)
        ):
            continue
        message = f"{argument}: no loaded module has the type {kind!r}"
        if module := catalogue().get(kind):
            message += f"; it is in the module {module!r}"
        elif close := _closest_type(kind, available):
            message += f"; did you mean {close!r}?"
        warn_caller(message)


@lru_cache(maxsize=128)  # difflib costs more than a lookup, and calls repeat
def _closest_type(kind: str, available: frozenset[str]) -> str | None:
    """Return the available type spelled most like *kind*, or None."""
    return next(iter(difflib.get_close_matches(kind, sorted(available), n=1)), None)


def warn_caller(message: str) -> None:
    """Issue a ``UserWarning`` at the first caller outside this package."""
    warnings.warn(message, UserWarning, skip_file_prefixes=(_PACKAGE_DIR,))


def _min_tier_error(value: object) -> str:
    message = (
        f"min_tier={value!r} is not valid; "
        f"expected one of {', '.join(map(repr, _WEAKEST_ACCEPTED))} or None"
    )
    if isinstance(value, str):
        close = difflib.get_close_matches(
            value.lower(), _WEAKEST_ACCEPTED, n=1, cutoff=0.5
        )
        if close:
            message += f"; did you mean {close[0]!r}?"
    return message


def _preferred_types(value: str | Collection[str] | None) -> frozenset[str]:
    if value is None:
        return frozenset()
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, Collection) or not all(isinstance(n, str) for n in names):
        raise TypeError(
            "prefer_types must be an entity type or a collection of them, such as "
            f"['org.development_finance_provider']; got {value!r}"
        )
    if not names or not all(name.strip() for name in names):
        raise ValueError(
            "prefer_types must name at least one entity type; "
            "pass None to leave ties unbroken"
        )
    return frozenset(names)
