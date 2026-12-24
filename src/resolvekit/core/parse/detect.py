"""Span detection and cross-pack arbitration.

The engine settles overlaps within a pack.  Cross-pack positional overlap
is then resolved here by ``arbitrate_cross_pack``.

The two selection layers are distinct:
- Intra-pack (``engine._sweep``): leftmost-longest; resolves "South Sudan" vs
  "Sudan" when both are geo.  ``stored_name_wins`` settles a stored name
  against one typed without its accents, here and across packs.
- Cross-pack (arbitrate_cross_pack): after linking; each span already has
  a confidence score, so the winner is the better-linked span, not just the
  longer surface form.  This is NOT the same as ``MultiPackRunner._run``'s
  candidate merge — that merges candidates for a single query string; here
  each span is its own already-linked query and the conflict is purely
  positional.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from resolvekit.core.model.result import ResolutionResult, ResolutionStatus
    from resolvekit.core.parse.automaton import _RawHit


# Lower value = higher priority when two spans have equal confidence.
# geo is preferred on ties: the geo pack has a calibrated confidence
# model (org has no calibrator).
_DOMAIN_PRIORITY: dict[str, int] = {"geo": 0, "org": 1}

# Large sentinel for packs not in the table — they lose all ties.
_DOMAIN_PRIORITY_DEFAULT = 99


class _LinkedSpan(NamedTuple):
    """A detected span together with its link outcome.

    Produced by ``link_span`` and consumed by ``arbitrate_cross_pack``
    and the engine assembler.

    Attributes:
        start: Start offset into the raw input string.
        end: End offset (exclusive) into the raw input string.
        surface: ``raw[start:end]``.
        entity_ids: Entity IDs from the automaton side-table (the hit
            payload; used for entity_types derivation in link.py).
        pack_id: Pack that produced the detection.
        result: Full ``ResolutionResult`` (may be NO_MATCH for NIL spans).
        status: Resolution status (mirrors ``result.status``).
        confidence: Calibrated confidence, or ``None`` for NIL spans
            where the engine found no candidates at all.
        entity_id: Resolved entity id (``None`` for NIL spans).
        entity_type: Entity type of the resolved entity (``None`` for NIL).
        is_spelling_correction: True when the surface is a misspelt name or one
            typed without its accents.
    """

    start: int
    end: int
    surface: str
    entity_ids: list[str]
    pack_id: str
    result: ResolutionResult
    status: ResolutionStatus
    confidence: float | None
    entity_id: str | None
    entity_type: str | None
    is_spelling_correction: bool = False
    # An aid agency that data lists under the name of the place it belongs to.
    yields_to_place: bool = False


# Places whose governments give aid, so that data lists an agency under their name.
# A town that shares an agency's acronym, such as Seco, is a coincidence.
_GOVERNED_TYPES = frozenset({"geo.country", "geo.admin1"})


def arbitrate_cross_pack(
    linked_spans: list[_LinkedSpan],
) -> list[_LinkedSpan]:
    """Resolve positional overlaps between spans from different packs.

    Two spans overlap when their ``[start, end)`` ranges intersect AND
    they come from different packs.  Same-pack overlaps are already
    resolved by the automaton's leftmost-longest algorithm, so this
    function only fires across packs.

    This is NOT the same as ``MultiPackRunner._run``'s candidate merge —
    that merges candidates for a single query string.  Here each span is
    an already-linked query; the conflict is purely positional.

    Algorithm: greedy sweep, ``O(m log m)`` in the number of spans.
    Sort spans by start offset, then scan forward keeping a "current
    winner" per overlapping cluster.  When a new span overlaps the winner,
    replace the winner only if the new span is strictly better.

    Selection rule (in preference order):
    1. RESOLVED beats NIL (NO_MATCH).  A span with ``status != NO_MATCH``
       always wins over a span with ``status == NO_MATCH``, regardless of
       confidence.
    2. A stored name beats a spelling correction, unless it is only part of
       the corrected name.
    3. An aid agency gives way to the country or admin1 area whose name is the
       same text, unless the caller gave the agency that name.
    4. Higher confidence wins.
    5. Tie-break by domain priority: ``_DOMAIN_PRIORITY["geo"] == 0``
       (lower = preferred), so geo wins when both have identical confidence.

    A correction must win every overlap with a stored name. One that loses any
    of them is left out first, so it displaces none of the others.

    Non-overlapping spans pass through untouched.

    Args:
        linked_spans: Linked spans in any order; may come from multiple
            packs and may overlap across packs.

    Returns:
        De-overlapped list of ``_LinkedSpan``s, sorted by ``start``.
    """
    if len(linked_spans) <= 1:
        return list(linked_spans)

    # Sort by start; stable within same start (keep insertion order).
    spans = _without_beaten_corrections(sorted(linked_spans, key=lambda s: s.start))

    result: list[_LinkedSpan] = []
    # winner: the span currently occupying the latest [start, end) range.
    winner: _LinkedSpan | None = None

    for span in spans:
        if winner is None:
            winner = span
            continue

        # No overlap: flush winner, start fresh.
        if span.start >= winner.end:
            result.append(winner)
            winner = span
            continue

        # Overlap between different packs — arbitrate.
        if span.pack_id == winner.pack_id:
            # Same pack shouldn't overlap (AC is leftmost-longest), but if it
            # somehow does, keep whichever ends later (longer match wins).
            if span.end > winner.end:
                winner = span
            continue

        # Different-pack overlap: pick the better-linked span.
        winner = _pick_winner(winner, span)

    if winner is not None:
        result.append(winner)

    return result


def _without_beaten_corrections(spans: list[_LinkedSpan]) -> list[_LinkedSpan]:
    """Drop each correction that loses to a stored name of another pack.

    *spans* are ordered by start offset. The stored names of one pack do not
    overlap each other, so their end offsets are in order too.
    """
    stored: dict[str, list[_LinkedSpan]] = {}
    for span in spans:
        if not span.is_spelling_correction:
            stored.setdefault(span.pack_id, []).append(span)
    offsets = {
        pack: ([span.start for span in names], [span.end for span in names])
        for pack, names in stored.items()
    }

    def stands(span: _LinkedSpan) -> bool:
        return all(
            _pick_winner(name, span) is span
            for pack, (starts, ends) in offsets.items()
            if pack != span.pack_id
            for name in stored[pack][
                bisect_right(ends, span.start) : bisect_left(starts, span.end)
            ]
        )

    return [span for span in spans if not span.is_spelling_correction or stands(span)]


def stored_name_wins(
    stored: _LinkedSpan | _RawHit, corrected: _LinkedSpan | _RawHit
) -> bool:
    """Whether a stored name beats a spelling correction that overlaps it.

    It loses only when it is a part of the corrected name, as "Russie" is of
    "Federation de Russie".
    """
    part = corrected.start <= stored.start and stored.end <= corrected.end
    same = (corrected.start, corrected.end) == (stored.start, stored.end)
    return same or not part


def _pick_winner(a: _LinkedSpan, b: _LinkedSpan) -> _LinkedSpan:
    """Return the better of two overlapping, differently-packed spans.

    Priority (desc): RESOLVED > NIL; stored name > spelling correction that
    does not extend past it; country or region > agency listed under its name; higher
    confidence; lower domain rank.
    """
    from resolvekit.core.model.result import ResolutionStatus

    a_nil = a.status == ResolutionStatus.NO_MATCH
    b_nil = b.status == ResolutionStatus.NO_MATCH

    # Rule 1: RESOLVED beats NIL.
    if a_nil and not b_nil:
        return b
    if b_nil and not a_nil:
        return a

    # Rule 2: a stored name beats a correction.
    if a.is_spelling_correction != b.is_spelling_correction:
        corrected, stored = (a, b) if a.is_spelling_correction else (b, a)
        if stored_name_wins(stored, corrected):
            return stored

    # Rule 3: a country or region beats the agency listed under its name.
    if (a.start, a.end) == (b.start, b.end) and a.yields_to_place != b.yields_to_place:
        other = b if a.yields_to_place else a
        if other.entity_type in _GOVERNED_TYPES:
            return other

    # Rules 4 and 5: higher confidence (None = 0.0), then domain priority, where
    # the lower value is preferred.
    def rank(span: _LinkedSpan) -> tuple[float, int]:
        priority = _DOMAIN_PRIORITY.get(span.pack_id, _DOMAIN_PRIORITY_DEFAULT)
        return span.confidence or 0.0, -priority

    return max(a, b, key=rank)


__all__ = [
    "_DOMAIN_PRIORITY",
    "_LinkedSpan",
    "arbitrate_cross_pack",
    "stored_name_wins",
]
