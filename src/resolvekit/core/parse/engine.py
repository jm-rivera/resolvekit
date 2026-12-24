"""Parse engine: orchestrates detect → link → arbitrate → assemble.

``parse_one`` and ``parse_documents`` are the internal entry points called
by the public ``Resolver.parse()`` and ``Resolver.parse_bulk()`` methods.

Cost model (``parse_one``)
--------------------------
Per document: ``O(spans x packs x passes x pipeline)``; each span is a
full ``PipelineRunner._run`` call.

One type lookup per pack covers the document. Same-typed spans share
a prepared context and repeated surfaces can reuse cached decisions.
When ``to=`` is set, the pivot hydrates unique resolved identities by pack.

Use one Resolver per worker thread.

No quadratic cost in overlap/arbitration (greedy sweep is ``O(m log m)``).
"""

from __future__ import annotations

import math
import time
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable

    from resolvekit.core.model.query import ResolutionContext
    from resolvekit.core.model.result import ReasonCode
    from resolvekit.core.parse.automaton import _RawHit
    from resolvekit.core.parse.detect import _LinkedSpan
    from resolvekit.core.parse.link import ParseBackend
    from resolvekit.core.parse.result import DroppedSpan, ParsedEntity
    from resolvekit.core.registry import ParsePolicy


def parse_one(
    raw: str,
    *,
    backend: ParseBackend,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    confidence_threshold: float | None,
    include_nil: bool,
    correct_spelling: bool = False,
    row_idx: int | None = None,
    deadline: float | None = None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None = None,
) -> tuple[list[ParsedEntity], list[DroppedSpan]]:
    """Detect, link, arbitrate, and assemble entities for one text.

    Flow:
    1. Route packs (pin via *domain* or default to all available).
    2. For each routed pack, get or build its ``PackAutomaton`` (cached).
    3. Call ``automaton.find(raw)`` → ``list[_RawHit]``.
    4. Create a per-call ``ctx_cache`` for context interning.
    5. ``link_span`` the hits that do not overlap (see ``_sweep``) →
       ``_LinkedSpan | DroppedSpan``.
    6. Split linked vs. dropped spans.
       With ``correct_spelling``, add misspelt names found between the
       exact mentions.
    7. ``arbitrate_cross_pack`` over linked spans.
    8. Assemble ``ParsedEntity`` objects.
    9. Sort by ``start`` offset; return ``(entities, dropped)``.

    Cost model: see module docstring.

    Args:
        raw: Free-text input string.
        backend: Resolver seam implementing ``ParseBackend``.
        domain: Pack(s) to route to; ``None`` routes to all available.
        context: Caller-supplied resolution hints (country, as_of, etc.).
        confidence_threshold: Override minimum calibrated confidence.
            ``None`` uses each pack's built-in threshold.
        include_nil: When True, below-threshold detected spans are included
            in ``entities`` with ``status=NO_MATCH``; when False they go
            to ``dropped_spans``.
        correct_spelling: Also link misspelt names of the types a pack lists in
            ``ParsePolicy.spelling_types``, where no exact mention stands.
        row_idx: Row index tag for ``parse_documents``; ``None`` for
            single-text ``parse()`` calls.

    Returns:
        ``(entities, dropped_spans)`` tuple.  ``entities`` is sorted by
        ``start`` offset; ``dropped_spans`` is in detection order.
    """
    from resolvekit.core.model.result import ReasonCode
    from resolvekit.core.parse.automaton import build_or_get_automaton, hide_nested
    from resolvekit.core.parse.detect import arbitrate_cross_pack
    from resolvekit.core.parse.link import link_span, names_an_entity
    from resolvekit.core.parse.result import DroppedSpan, ParsedEntity
    from resolvekit.core.registry.parsing import parse_policy_for

    if not raw or not raw.strip():
        return [], []

    # Step 1: route packs.
    target_packs = _resolve_target_packs(domain, backend)

    # Step 4: context intern cache (scoped to this call, not shared across rows).
    ctx_cache: dict = {}

    linked_spans: list[_LinkedSpan] = []
    exact_hits: list[_RawHit] = []
    dropped_spans: list[DroppedSpan] = []
    entity_types_hint = context.entity_types if context else None

    def link(
        pack_id: str, policy: ParsePolicy, types: dict[str, str], hit: _RawHit
    ) -> _LinkedSpan | DroppedSpan | None:
        if _expired(deadline, failures, pack_id):
            return None
        return link_span(
            hit,
            backend=backend,
            base_context=context,
            confidence_threshold=confidence_threshold,
            ctx_cache=ctx_cache,
            include_nil=include_nil,
            policy=policy,
            deadline=deadline,
            entity_types=frozenset(
                types[eid] for eid in hit.entity_ids if eid in types
            ),
            failures=failures,
        )

    for pack_id in target_packs:
        if _expired(deadline, failures, pack_id):
            break
        try:
            store = backend.store_for(pack_id)
        except (ValueError, AttributeError):
            if failures is not None:
                failures.append((pack_id, (ReasonCode.STORE_ERROR,)))
            continue

        policy = parse_policy_for(backend, pack_id)
        version = backend.data_version_summary() or ""
        small_prefixes = (
            policy.index_prefixes(entity_types_hint) if policy.index_prefixes else None
        )

        if small_prefixes is not None and not small_prefixes:
            # Stores treat falsey filters as unrestricted.
            continue
        automaton = build_or_get_automaton(
            store=store,
            profile=policy.profile,
            pack_id=pack_id,
            small_or_full="small" if small_prefixes is not None else "full",
            small_prefixes=small_prefixes,
            data_version_summary=version,
        )
        if _expired(deadline, failures, pack_id):
            break
        hits = automaton.find(raw, overlapping=True)
        if not hits:
            continue
        if correct_spelling:
            exact_hits.extend(hit for hit in hits if not hit.folded)
        # A document can repeat the same surface thousands of times. Read
        # only the type column, once per distinct ID in this pack.
        try:
            types = store.entity_types_by_id(
                {eid for hit in hits for eid in hit.entity_ids}
            )
        except OSError:
            if failures is not None:
                failures.append((pack_id, (ReasonCode.STORE_ERROR,)))
            continue
        if entity_types_hint:
            allowed = set(entity_types_hint)
            if policy.compatible_types:
                for kind in entity_types_hint:
                    allowed.update(policy.compatible_types(kind))
            types = {eid: kind for eid, kind in types.items() if kind in allowed}
            eligible = []
            excluded = []
            for hit in hits:
                owners = [eid for eid in hit.entity_ids if eid in types]
                if owners:
                    code = hit.code_shaped or (
                        hit.noncode_owners is not None
                        and hit.noncode_owners.isdisjoint(owners)
                    )
                    eligible.append(hit._replace(entity_ids=owners, code_shaped=code))
                else:
                    excluded.append(hit)
            hits = hide_nested(eligible, excluded)
        for outcome in _sweep(hits, partial(link, pack_id, policy, types)):
            if isinstance(outcome, DroppedSpan):
                dropped_spans.append(outcome)
            else:
                linked_spans.append(outcome)

    if correct_spelling:
        corrected, unconfirmed = _link_misspelt(
            raw,
            taken={(span.start, span.end) for span in linked_spans}
            | {(hit.start, hit.end) for hit in exact_hits if names_an_entity(hit)},
            target_packs=target_packs,
            backend=backend,
            context=context,
            confidence_threshold=confidence_threshold,
            ctx_cache=ctx_cache,
            deadline=deadline,
            failures=failures,
        )
        linked_spans.extend(corrected)
        dropped_spans.extend(unconfirmed)

    # Step 7: cross-pack arbitration.
    arbitrated = arbitrate_cross_pack(linked_spans)

    # Step 8: assemble ParsedEntity objects.
    entities: list[ParsedEntity] = []
    for span in arbitrated:
        entities.append(
            ParsedEntity(
                surface=span.surface,
                start=span.start,
                end=span.end,
                entity_id=span.entity_id,
                entity_type=span.entity_type,
                pack_id=span.pack_id,
                status=span.status,
                confidence=span.confidence,
                resolution=span.result,
                row_idx=row_idx,
                output=None,  # output pivot applied by caller if needed
                is_spelling_correction=span.is_spelling_correction,
            )
        )

    # Step 9: sort by start offset.
    entities.sort(key=lambda e: e.start)

    return entities, dropped_spans


def _sweep(
    hits: list[_RawHit],
    link: Callable[[_RawHit], _LinkedSpan | DroppedSpan | None],
) -> list[_LinkedSpan | DroppedSpan]:
    """Link the hits of one pack that do not overlap, in text order.

    Stored names are settled first, longest first at each offset. A name typed
    without its accents then replaces the stored names that are only a part of
    it. If that longer name is not confirmed, the stored names stay.

    Args:
        hits: Overlapping hits in text order, longest first at each offset.
        link: Links one hit. Returns None once the deadline has passed.
    """
    from resolvekit.core.parse.detect import _LinkedSpan

    settled: list[tuple[_RawHit, _LinkedSpan | DroppedSpan]] = []
    end = 0
    for hit in hits:
        if hit.folded or hit.start < end:
            continue
        outcome = link(hit)
        if outcome is None:
            return [outcome for _, outcome in settled]
        settled.append((hit, outcome))
        end = hit.end

    starts = [hit.start for hit, _ in settled]
    ends = [hit.end for hit, _ in settled]
    replaced: set[int] = set()
    unaccented: list[_LinkedSpan | DroppedSpan] = []
    end = 0
    for hit in hits:
        if not hit.folded or hit.start < end:
            continue
        overlaps = range(bisect_right(ends, hit.start), bisect_left(starts, hit.end))
        if any(_keeps_its_place(*settled[i], hit) for i in overlaps):
            continue
        outcome = link(hit)
        if outcome is None:
            break
        unaccented.append(outcome)
        if isinstance(outcome, _LinkedSpan):
            replaced.update(overlaps)
            end = hit.end

    kept = [outcome for i, (_, outcome) in enumerate(settled) if i not in replaced]
    return sorted(kept + unaccented, key=lambda outcome: outcome.start)


def _keeps_its_place(
    stored: _RawHit, outcome: _LinkedSpan | DroppedSpan, unaccented: _RawHit
) -> bool:
    """Whether a stored name stands against an unaccented one that overlaps it.

    A stored name that was dropped or found no match still claims the words
    inside it.
    """
    from resolvekit.core.model.result import ResolutionStatus
    from resolvekit.core.parse.detect import _LinkedSpan, stored_name_wins

    if stored.start <= unaccented.start and unaccented.end <= stored.end:
        return True
    return (
        isinstance(outcome, _LinkedSpan)
        and outcome.status is not ResolutionStatus.NO_MATCH
        and stored_name_wins(stored, unaccented)
    )


def _link_misspelt(
    raw: str,
    *,
    taken: Iterable[tuple[int, int]],
    target_packs: list[str],
    backend: ParseBackend,
    context: ResolutionContext | None,
    confidence_threshold: float | None,
    ctx_cache: dict,
    deadline: float | None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None,
) -> tuple[list[_LinkedSpan], list[DroppedSpan]]:
    """Find and link misspelt names between the exact mentions in *taken*.

    ``resolve()`` judges each one again, under the caller's context and
    threshold. A correction stands only when it leads to the same entity.
    """
    from resolvekit.core.model.result import ReasonCode
    from resolvekit.core.parse.automaton import _RawHit
    from resolvekit.core.parse.link import link_span
    from resolvekit.core.parse.result import DroppedSpan
    from resolvekit.core.parse.spelling import build_or_get_index
    from resolvekit.core.registry.parsing import parse_policy_for

    occupied = set(taken)
    linked: list[_LinkedSpan] = []
    dropped: list[DroppedSpan] = []
    for pack_id in target_packs:
        policy = parse_policy_for(backend, pack_id)
        types = policy.spelling_types
        if types and context is not None and context.entity_types:
            wanted = set(context.entity_types)
            if policy.compatible_types:
                for kind in context.entity_types:
                    wanted.update(policy.compatible_types(kind))
            types &= wanted
        if not types:
            continue
        if _expired(deadline, failures, pack_id):
            break
        try:
            index = build_or_get_index(
                store=backend.store_for(pack_id),
                profile=policy.profile,
                pack_id=pack_id,
                entity_types=types,
                rival_types=policy.spelling_rivals,
                data_version_summary=backend.data_version_summary() or "",
            )
        except (ValueError, AttributeError, OSError):
            if failures is not None:
                failures.append((pack_id, (ReasonCode.STORE_ERROR,)))
            continue
        for found in index.find(raw, taken=occupied):
            if _expired(deadline, failures, pack_id):
                break
            outcome = link_span(
                _RawHit(
                    start=found.start,
                    end=found.end,
                    surface=found.surface,
                    entity_ids=[found.entity_id],
                    pack_id=pack_id,
                ),
                backend=backend,
                base_context=context,
                confidence_threshold=confidence_threshold,
                ctx_cache=ctx_cache,
                include_nil=False,
                policy=policy,
                deadline=deadline,
                entity_types=types,
                failures=failures,
            )
            if isinstance(outcome, DroppedSpan):
                dropped.append(outcome)
            elif outcome.entity_id == found.entity_id:
                linked.append(outcome._replace(is_spelling_correction=True))
                occupied.add((found.start, found.end))
            else:
                dropped.append(
                    DroppedSpan(
                        surface=found.surface,
                        start=found.start,
                        end=found.end,
                        pack_id=pack_id,
                        reason="spelling_unconfirmed",
                    )
                )
    return linked, dropped


def _expired(
    deadline: float | None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None,
    pack: str,
) -> bool:
    """Check between units of work, keeping completed results intact."""
    if deadline is None or time.monotonic() < deadline:
        return False
    if failures is not None:
        from resolvekit.core.model.result import ReasonCode

        failures.append((pack, (ReasonCode.TIMEOUT,)))
    return True


def coerce_to_str_list(values: Any) -> list[str]:
    """Coerce a sequence of values to ``list[str]`` for ``parse_documents``.

    None and NaN-like values become empty strings so the engine skips them
    (empty/whitespace rows produce zero entities in ``parse_one``).

    Args:
        values: Any iterable whose elements will be coerced to strings.

    Returns:
        List of strings, one per input element.
    """
    result: list[str] = []
    for v in values:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            result.append("")
        else:
            result.append(str(v))
    return result


def parse_documents(
    values: Sequence[str],
    *,
    tag_rows: bool = True,
    backend: ParseBackend,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    confidence_threshold: float | None,
    include_nil: bool,
    correct_spelling: bool = False,
    deadline: float | None = None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None = None,
) -> tuple[list[ParsedEntity], list[DroppedSpan]]:
    """Parse one or more documents, tagging row indices only for a column.

    Each row gets a fresh ``ctx_cache`` (context interning is scoped to one
    document; it never crosses rows). Use one Resolver per worker thread.

    Cost model: per row, ``O(spans x packs x passes x pipeline)``.  See
    ``parse_one`` docstring for the full cost model including interning
    savings and ``to=`` hydration cost.

    Args:
        values: Sequence of raw text values (one per row).
        tag_rows: Preserve source positions for column input.
        backend: Resolver seam implementing ``ParseBackend``.
        domain: Pack(s) to route to; ``None`` routes to all available.
        context: Caller-supplied resolution hints shared across all rows.
        confidence_threshold: Override minimum calibrated confidence.
        include_nil: Surface detected-but-below-threshold spans as NIL
            entities (``status=NO_MATCH``) when True.
        correct_spelling: Also link misspelt names (see ``parse_one``).

    Returns:
        ``(entities, dropped_spans)`` with all rows concatenated.
        Each entity carries its ``row_idx`` for identification.
    """
    all_entities: list = []
    all_dropped: list = []

    for i, raw in enumerate(values):
        if _expired(deadline, failures, "parse"):
            break
        entities, dropped = parse_one(
            raw,
            backend=backend,
            domain=domain,
            context=context,
            confidence_threshold=confidence_threshold,
            include_nil=include_nil,
            correct_spelling=correct_spelling,
            row_idx=i if tag_rows else None,
            failures=failures,
            deadline=deadline,
        )
        all_entities.extend(entities)
        all_dropped.extend(dropped)

    return all_entities, all_dropped


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_target_packs(
    domain: str | list[str] | None,
    backend: ParseBackend,
) -> list[str]:
    """Return the ordered list of pack IDs to detect over.

    When *domain* is None, defaults to all available packs (sorted for
    determinism).  A single string or list is intersected with available
    packs so callers can pass unknown domains without errors (silently
    skipped — e.g. requesting "org" on a geo-only resolver).
    """
    available = backend.available_packs
    if domain is None:
        return sorted(available)
    requested = [domain] if isinstance(domain, str) else list(domain)
    # Preserve caller-supplied order; skip unknown packs silently.
    return [p for p in requested if p in available]


__all__ = [
    "parse_documents",
    "parse_one",
]
