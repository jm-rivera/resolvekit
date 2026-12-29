"""Rules for the matches a caller accepts, applied after the decision."""

from __future__ import annotations

import difflib
import os
import sys
import warnings
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

from resolvekit.capabilities._declarations import preferred_types
from resolvekit.core.config import _Unset
from resolvekit.core.engine.tier_utils import (
    EXACT_TIERS,
    MAX_RESULT_CANDIDATES,
    match_tier_rank,
)
from resolvekit.core.errors import GroupTermsWarning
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


_PACKAGE_DIR = str(Path(__file__).parents[3]) + os.sep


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
        if not self._accepts(winning_match(result)) or self._prefers(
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
        if ReasonCode.MATCHER_CONFLICT in result.reasons:
            return result  # An entity type does not show which answer is right.
        exact = result._explicit_candidates or (
            *filter(_is_exact, result.candidates),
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

    def _prefers(
        self, other: ResolutionResult, *, over: ResolutionResult, get_entity: _GetEntity
    ) -> bool:
        """Whether a preferred type is a reason to answer *other* and not *over*."""

        def preferred(
            match: ResolutionResult | CandidateSummary, pack_id: str | None
        ) -> bool:
            if match.entity_id is None:
                return False
            entity = get_entity(pack_id, match.entity_id)
            return entity is not None and self._is_preferred(
                pack_id, entity.entity_type
            )

        if not self.preferred or preferred(over, over.pack_id):
            return False
        if other.is_resolved:
            return preferred(other, other.pack_id)
        return over.is_resolved and any(
            preferred(c, c.pack_id or other.pack_id)
            for c in other.candidates
            if _is_exact(c)
        )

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

        A runner-up never replaces a dropped winner. The remaining candidates are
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
            if not kept and not _REFUSALS.isdisjoint(result.reasons):
                update["reasons"] = (ReasonCode.BELOW_MIN_TIER,)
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


# Reasons for a near miss that are about its best candidate.
_REFUSALS: Final = frozenset(
    {
        ReasonCode.BELOW_CONFIDENCE_THRESHOLD,
        ReasonCode.PARTIAL_NAME,
        ReasonCode.WEAK_SPELLING_CORRECTION,
    }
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
    kinds: Collection[str],
    *,
    available: frozenset[str],
    argument: str,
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


@dataclass(frozen=True, slots=True)
class CallSite:
    """The line of the user's code where a call was written that runs later.

    Attributes:
        filename: File of the line.
        lineno: Number of the line.
        module: Module of the line, for warning filters that name one.
        registry: Where Python records the warnings already shown for the module.
        terms: The ``GroupTermsWarning`` messages already issued for the call.
    """

    filename: str
    lineno: int
    module: str
    registry: dict[Any, Any]
    terms: set[str] = field(default_factory=set)

    @classmethod
    def of_caller(cls) -> CallSite:
        """Return the line of the first caller outside this package."""
        frame = sys._getframe()
        while frame.f_back and frame.f_code.co_filename.startswith(_PACKAGE_DIR):
            frame = frame.f_back
        return cls(
            frame.f_code.co_filename,
            frame.f_lineno,
            frame.f_globals.get("__name__", "<unknown>"),
            frame.f_globals.setdefault("__warningregistry__", {}),
        )

    def warn(self, message: str, category: type[Warning]) -> None:
        """Issue a warning at the line. Each message about terms is issued once."""
        if message in self.terms:
            return
        warnings.warn_explicit(
            message,
            category,
            self.filename,
            self.lineno,
            module=self.module,
            registry=self.registry,
        )
        # Not reached if a filter raises, so that the next run raises again.
        if category is GroupTermsWarning:
            self.terms.add(message)


_call_site: ContextVar[CallSite | None] = ContextVar("call_site", default=None)


@contextmanager
def warnings_at(site: CallSite) -> Iterator[None]:
    """Point the warnings of ``warn_caller`` at *site*.

    Polars runs an expression in frames of its own, and sometimes in another thread,
    so the stack does not lead to the user's code.
    """
    token = _call_site.set(site)
    try:
        yield
    finally:
        _call_site.reset(token)


def warn_caller(message: str, category: type[Warning] = UserWarning) -> None:
    """Issue a warning at the first caller outside this package."""
    if (site := _call_site.get()) is not None:
        site.warn(message, category)
    else:
        warnings.warn(message, category, skip_file_prefixes=(_PACKAGE_DIR,))
