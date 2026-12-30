"""The ``min_tier`` rule: which matches are strong enough to accept."""

from __future__ import annotations

import difflib
from typing import Literal

from resolvekit._core.model.result import (
    CandidateSummary,
    MatchTier,
    ResolutionResult,
)

type MinTier = Literal["exact", "acronym", "fts"]

_WEAKEST_ACCEPTED: dict[str, MatchTier] = {
    "exact": MatchTier.EXACT_NAME,
    "acronym": MatchTier.ACRONYM,
    "fts": MatchTier.FTS,
}


def weakest_accepted(min_tier: MinTier | None) -> MatchTier | None:
    """Return the weakest tier that *min_tier* accepts, or None for any.

    Raises:
        ValueError: If ``min_tier`` is not a known tier.
    """
    if min_tier is None:
        return None
    weakest = _WEAKEST_ACCEPTED.get(min_tier) if isinstance(min_tier, str) else None
    if weakest is None:
        raise ValueError(_min_tier_error(min_tier))
    return weakest


def min_tier_name(weakest: MatchTier) -> str:
    """Return the ``min_tier`` value whose weakest accepted tier is *weakest*."""
    return next(name for name, tier in _WEAKEST_ACCEPTED.items() if tier is weakest)


def reaches_tier(
    match: ResolutionResult | CandidateSummary, weakest: MatchTier | None
) -> bool:
    """Whether a match reaches the tier without a spelling correction."""
    # The engine imports this package, so the import waits until the first call.
    from resolvekit._core.engine.tier_utils import match_tier_rank

    return not match.is_spelling_correction and match_tier_rank(
        match.match_tier
    ) >= match_tier_rank(weakest)


def winning_candidate(result: ResolutionResult) -> CandidateSummary | None:
    """Return the listed candidate that a resolved result chose, if there is one."""
    return next(
        (
            c
            for c in result.candidates
            if c.entity_id == result.entity_id
            and (c.pack_id is None or c.pack_id == result.pack_id)
        ),
        None,
    )


def winning_match(result: ResolutionResult) -> ResolutionResult | CandidateSummary:
    """The part of a resolved result that says how its entity was matched.

    A tie broken in favour of a group carries no tier of its own.
    """
    if result.match_tier is not None:
        return result
    return winning_candidate(result) or result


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
