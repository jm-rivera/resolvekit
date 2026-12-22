"""Parse engine: orchestrates detect → link → arbitrate → assemble.

``parse_one`` and ``parse_bulk_rows`` are the internal entry points called
by the public ``Resolver.parse()`` and ``Resolver.parse_bulk()`` methods.

Cost model (``parse_one``)
--------------------------
Per document: ``O(spans x packs x passes x pipeline)``; each span is a
full ``PipelineRunner._run`` call.

With per-span context interning (step 2a in ``link_span``), **repeated
surfaces of the same entity-type within one ``parse()`` call hit the query
cache**. Entries are scoped to one Resolver and keyed by input and context
content.

When ``to=`` is set, add **one ``get_entity`` hydration per RESOLVED span**
(SQLite point read; not currently batched).

Use one Resolver per worker thread.

No quadratic cost in overlap/arbitration (greedy sweep is ``O(m log m)``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from resolvekit.core.model.query import ResolutionContext
    from resolvekit.core.model.result import ReasonCode
    from resolvekit.core.parse.link import ParseBackend
    from resolvekit.core.parse.result import DroppedSpan, ParsedEntity


def parse_one(
    raw: str,
    *,
    backend: ParseBackend,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    confidence_threshold: float | None,
    include_nil: bool,
    row_idx: int | None = None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None = None,
) -> tuple[list[ParsedEntity], list[DroppedSpan]]:
    """Detect, link, arbitrate, and assemble entities for one text.

    Flow:
    1. Route packs (pin via *domain* or default to all available).
    2. For each routed pack, get or build its ``PackAutomaton`` (cached).
    3. Call ``automaton.find(raw)`` → ``list[_RawHit]``.
    4. Create a per-call ``ctx_cache`` for context interning.
    5. ``link_span`` each hit → ``_LinkedSpan | DroppedSpan``.
    6. Split linked vs. dropped spans.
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
        row_idx: Row index tag for ``parse_bulk_rows``; ``None`` for
            single-text ``parse()`` calls.

    Returns:
        ``(entities, dropped_spans)`` tuple.  ``entities`` is sorted by
        ``start`` offset; ``dropped_spans`` is in detection order.
    """
    from resolvekit.core.model.result import ReasonCode
    from resolvekit.core.parse.automaton import build_or_get_automaton
    from resolvekit.core.parse.detect import arbitrate_cross_pack
    from resolvekit.core.parse.link import link_span
    from resolvekit.core.parse.result import DroppedSpan, ParsedEntity
    from resolvekit.core.registry.parsing import parse_policy_for

    if not raw or not raw.strip():
        return [], []

    # Step 1: route packs.
    target_packs = _resolve_target_packs(domain, backend)

    # Step 4: context intern cache (scoped to this call, not shared across rows).
    ctx_cache: dict = {}

    # Steps 2-3: detect per pack.
    all_hits_raw = []
    policies = {}
    entity_types_hint = context.entity_types if context else None
    for pack_id in target_packs:
        try:
            store = backend.store_for(pack_id)
        except (ValueError, AttributeError):
            if failures is not None:
                failures.append((pack_id, (ReasonCode.STORE_ERROR,)))
            continue

        policy = parse_policy_for(backend, pack_id)
        policies[pack_id] = policy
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
        hits = automaton.find(raw)
        all_hits_raw.extend(hits)

    # Step 5: link each hit.
    linked_spans = []
    dropped_spans: list[DroppedSpan] = []

    for hit in all_hits_raw:
        outcome = link_span(
            hit,
            backend=backend,
            base_context=context,
            confidence_threshold=confidence_threshold,
            ctx_cache=ctx_cache,
            include_nil=include_nil,
            policy=policies[hit.pack_id],
            failures=failures,
        )
        if isinstance(outcome, DroppedSpan):
            dropped_spans.append(outcome)
        else:
            linked_spans.append(outcome)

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
            )
        )

    # Step 9: sort by start offset.
    entities.sort(key=lambda e: e.start)

    return entities, dropped_spans


def coerce_to_str_list(values: Any) -> list[str]:
    """Coerce a sequence of values to ``list[str]`` for ``parse_bulk_rows``.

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


def parse_bulk_rows(
    values: Sequence[str],
    *,
    backend: ParseBackend,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    confidence_threshold: float | None,
    include_nil: bool,
) -> tuple[list[ParsedEntity], list[DroppedSpan]]:
    """``parse_one`` per row, tagging ``row_idx``; results concatenated.

    Each row gets a fresh ``ctx_cache`` (context interning is scoped to one
    document; it never crosses rows). Use one Resolver per worker thread.

    Cost model: per row, ``O(spans x packs x passes x pipeline)``.  See
    ``parse_one`` docstring for the full cost model including interning
    savings and ``to=`` hydration cost.

    Args:
        values: Sequence of raw text values (one per row).
        backend: Resolver seam implementing ``ParseBackend``.
        domain: Pack(s) to route to; ``None`` routes to all available.
        context: Caller-supplied resolution hints shared across all rows.
        confidence_threshold: Override minimum calibrated confidence.
        include_nil: Surface detected-but-below-threshold spans as NIL
            entities (``status=NO_MATCH``) when True.

    Returns:
        ``(entities, dropped_spans)`` with all rows concatenated.
        Each entity carries its ``row_idx`` for identification.
    """
    all_entities: list = []
    all_dropped: list = []

    for i, raw in enumerate(values):
        entities, dropped = parse_one(
            raw,
            backend=backend,
            domain=domain,
            context=context,
            confidence_threshold=confidence_threshold,
            include_nil=include_nil,
            row_idx=i,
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
    "parse_bulk_rows",
    "parse_one",
]
