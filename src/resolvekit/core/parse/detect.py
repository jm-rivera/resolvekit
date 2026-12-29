"""Span detection and cross-pack arbitration.

Detection keeps the leftmost-longest name within a pack, so "South Sudan" beats
"Sudan". Packs that find the same name decide it together.
``arbitrate_cross_pack`` settles the other overlaps between packs after linking.
``stored_name_wins`` settles a stored name against one typed without its
accents, within and across packs.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from resolvekit.core.model.result import ResolutionResult, ResolutionStatus
    from resolvekit.core.parse.automaton import _RawHit


# Lower wins when score ties. geo is preferred because it has a calibrator
# and org does not.
_DOMAIN_PRIORITY: dict[str, int] = {"geo": 0, "org": 1}

# Unlisted packs lose all ties.
_DOMAIN_PRIORITY_DEFAULT = 99

_ARTICLE = re.compile(r"the\s+", re.IGNORECASE)


class _LinkedSpan(NamedTuple):
    """A detected span together with its link outcome.

    Produced by ``finish_span`` and consumed by ``arbitrate_cross_pack``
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
        score: The score of the link, or ``None`` for NIL spans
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
    score: float | None
    entity_id: str | None
    entity_type: str | None
    is_spelling_correction: bool = False
    # An aid agency that data lists under the name of the place it belongs to.
    yields_to_place: bool = False


def arbitrate_cross_pack(
    linked_spans: list[_LinkedSpan],
) -> list[_LinkedSpan]:
    """Resolve positional overlaps between spans from different packs.

    A greedy sweep by start offset keeps one winner per run of overlapping
    spans. Spans that no winner overlaps are swept again, so a place stays when
    the longer name that held it loses to another span. The preferences, in
    order, are:

    1. A linked or ambiguous span beats NO_MATCH, whatever the score.
    2. A stored name beats a spelling correction, unless it is only part of
       the corrected name.
    3. An aid agency gives way to the country or admin1 area whose name is the
       same text, unless the caller gave the agency that name.
    4. A stored name beats one inside it, so "Bank of Portugal" beats "Portugal".
       A leading "the" does not count.
    5. Higher score wins.
    6. Lower ``_DOMAIN_PRIORITY`` breaks a tie, so geo wins.

    A correction must win every overlap with a stored name. One that loses any
    of them is left out first, so it displaces none of the others.

    Args:
        linked_spans: Linked spans in any order; may come from multiple
            packs and may overlap across packs.

    Returns:
        De-overlapped list of ``_LinkedSpan``s, sorted by ``start``.
    """
    if len(linked_spans) <= 1:
        return list(linked_spans)

    # A total order, so the order of the caller's domains does not change the answer.
    ordered = sorted(linked_spans, key=lambda s: (s.start, -s.end, s.pack_id))
    left = _without_beaten_corrections(ordered)
    kept: list[_LinkedSpan] = []
    while left:
        kept = sorted([*kept, *_sweep(left)], key=lambda s: s.start)
        starts = [span.start for span in kept]
        ends = [span.end for span in kept]
        left = [
            span
            for span in left
            if bisect_right(ends, span.start) == bisect_left(starts, span.end)
        ]
    return kept


def _sweep(spans: list[_LinkedSpan]) -> list[_LinkedSpan]:
    """Keep one winner per run of overlapping spans, which are ordered by start."""
    result: list[_LinkedSpan] = []
    winner: _LinkedSpan | None = None

    for span in spans:
        if winner is None:
            winner = span
            continue

        if span.start >= winner.end:
            result.append(winner)
            winner = span
            continue

        if span.pack_id == winner.pack_id:
            # Detection should not overlap within a pack. If it does, keep the
            # span that ends later.
            if span.end > winner.end:
                winner = span
            continue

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


def start_after_article(span: _LinkedSpan | _RawHit) -> int:
    """Return where the name in *span* starts, after a leading "the"."""
    article = _ARTICLE.match(span.surface)
    return span.start + (article.end() if article else 0)


def _pick_winner(a: _LinkedSpan, b: _LinkedSpan) -> _LinkedSpan:
    """Return the better of two overlapping spans of different packs.

    ``arbitrate_cross_pack`` lists the preferences.
    """
    from resolvekit.core.model.result import ResolutionStatus

    a_nil = a.status == ResolutionStatus.NO_MATCH
    b_nil = b.status == ResolutionStatus.NO_MATCH

    if a_nil and not b_nil:
        return b
    if b_nil and not a_nil:
        return a

    if a.is_spelling_correction != b.is_spelling_correction:
        corrected, stored = (a, b) if a.is_spelling_correction else (b, a)
        if stored_name_wins(stored, corrected):
            return stored

    if (a.start, a.end) == (b.start, b.end) and a.yields_to_place != b.yields_to_place:
        other = b if a.yields_to_place else a
        if other.result._is_governed:
            return other

    if not (a.is_spelling_correction or b.is_spelling_correction):
        longer, shorter = (a, b) if a.end - a.start >= b.end - b.start else (b, a)
        for whole, part in ((longer, shorter), (shorter, longer)):
            if (
                start_after_article(whole) <= start_after_article(part)
                and part.end <= whole.end
                and (whole.start, whole.end) != (part.start, part.end)
            ):
                return whole

    def rank(span: _LinkedSpan) -> tuple[float, int]:
        priority = _DOMAIN_PRIORITY.get(span.pack_id, _DOMAIN_PRIORITY_DEFAULT)
        return span.score or 0.0, -priority

    return max(a, b, key=rank)


__all__ = [
    "_DOMAIN_PRIORITY",
    "_LinkedSpan",
    "arbitrate_cross_pack",
    "start_after_article",
    "stored_name_wins",
]
