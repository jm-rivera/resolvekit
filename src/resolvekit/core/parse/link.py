"""Span linking: turn a detected ``_RawHit`` into a ``_LinkedSpan`` or ``DroppedSpan``.

``link_span`` is the per-span hot path:
1. Derive entity_types from the automaton side-table payload.
2. Build (or intern) a per-span ``ResolutionContext`` that pins the pack
   domain and supplies entity_types so the short-input gate is unlocked.
3. Call ``backend._resolve_one(...)`` — the resolver runs its full pipeline
   and returns a ``ResolutionResult`` with a live ``_explainer`` weakref.
4. Apply the confidence threshold: status ≥ threshold → ``_LinkedSpan``
   (RESOLVED/AMBIGUOUS); below threshold → NIL ``_LinkedSpan``
   (NO_MATCH) when ``include_nil`` is True; otherwise drop.
5. Sentinel or short-input gate rejects, and failed lookups → ``DroppedSpan``.

Contexts are interned within one document. The resolver cache keys by value.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from resolvekit.core.parse.automaton import _SHORT_ALPHA_MAX_LEN
from resolvekit.core.registry.parsing import parse_policy_for

if TYPE_CHECKING:
    from collections.abc import Sequence

    from resolvekit.core.model.matcher_answers import RowAnswers
    from resolvekit.core.model.query import ResolutionContext
    from resolvekit.core.model.result import ReasonCode, ResolutionResult
    from resolvekit.core.parse.automaton import _RawHit
    from resolvekit.core.parse.detect import _LinkedSpan
    from resolvekit.core.parse.result import DroppedSpan
    from resolvekit.core.registry import ParsePolicy
    from resolvekit.core.store.interface import EntityStore
    from resolvekit.core.util.normalization import TextNormalizer


# When True, spans whose resolved entity_type is "geo.continent" or
# "geo.continental_union" are dropped from parse output.  These broad
# geographic groupings are almost never the intended parse mention (e.g.
# "South America" → wikidataId/Q18, type geo.continent).  Flip to False
# if a gold evaluation row requires a continent in the output.
_EXCLUDE_CONTINENTS: bool = True

# Entity types that are excluded when _EXCLUDE_CONTINENTS is True.
_CONTINENT_TYPES: frozenset[str] = frozenset({"geo.continent", "geo.continental_union"})


@runtime_checkable
class ParseBackend(Protocol):
    """Structural protocol for the resolver seam used by parse/link/engine.

    Minimal interface that decouples the parsing engine from the Resolver facade.
    Any object satisfying these methods can be a valid backend.
    """

    def _resolve_one(
        self,
        text: str,
        *,
        context: ResolutionContext | None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        """Resolve *text* and return a ``ResolutionResult`` with ``_explainer`` set.

        This is the linking path; the returned result carries a live
        ``_explainer`` weakref so ``result.explain()`` works on the span.
        Delegates to ``Resolver._resolve_inner`` with ``include_entity=False``
        (the entity can be hydrated later if ``to=`` is set).
        """
        ...

    @property
    def pack_normalizers(self) -> dict[str, TextNormalizer]:
        """Per-pack ``TextNormalizer`` instances keyed by pack ID."""
        ...

    @property
    def available_packs(self) -> frozenset[str]:
        """Set of valid pack IDs this backend has loaded."""
        ...

    def store_for(self, pack_id: str) -> EntityStore:
        """Return the ``EntityStore`` backing the given pack."""
        ...

    def data_version_summary(self) -> str:
        """Opaque data-version string (e.g. ``"2026.06"``), or empty string."""
        ...


class MentionMatchers(Protocol):
    """The custom matchers of one call, as ``parse_documents`` uses them."""

    def ask(self, texts: Sequence[str], *, exact: bool) -> list[RowAnswers]:
        """Return the answers for each text, sending it once in the whole call.

        Raises:
            TimeoutError: If the call runs out of time.
        """
        ...

    def link(
        self,
        text: str,
        *,
        context: ResolutionContext,
        answers: RowAnswers,
        built: ResolutionResult | None = None,
    ) -> ResolutionResult:
        """Combine *answers* with the built-in match, or with *built* if given."""
        ...


# ---------------------------------------------------------------------------
# link_span
# ---------------------------------------------------------------------------


def link_span(
    hit: _RawHit,
    *,
    backend: ParseBackend,
    base_context: ResolutionContext | None,
    confidence_threshold: float | None,
    ctx_cache: dict,
    include_nil: bool,
    policy: ParsePolicy | None = None,
    entity_types: frozenset[str] | None = None,
    deadline: float | None = None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None = None,
) -> _LinkedSpan | DroppedSpan:
    """Link one detected span to an entity via the resolution engine.

    Builds a per-span ``ResolutionContext`` (entity_types + pinned domain
    from the hit's payload — unlocks the short-input gate, avoids 2x AutoRouter
    fan-out), calls ``backend._resolve_one(...)``, applies the confidence
    threshold, and returns either a ``_LinkedSpan`` (RESOLVED/AMBIGUOUS or
    NIL when ``include_nil`` is True) or a ``DroppedSpan`` when a precision
    gate rejects the span.

    Args:
        hit: Raw detection from ``PackAutomaton.find()``.
        backend: Resolver seam implementing ``ParseBackend``.
        base_context: Caller-supplied ``context=`` arg; country/as_of/parent_ids
            are preserved alongside the eligible automaton types.
        confidence_threshold: Minimum calibrated score for RESOLVED.  ``None``
            uses the pack's built-in threshold (the resolver applies it).
        ctx_cache: Intern map owned by ``parse_one``; keyed on
            ``(frozenset(entity_types), country, tuple(parent_ids), as_of)``.
            Same-typed spans reuse one prepared context within a document.
        include_nil: When False, below-threshold spans return ``DroppedSpan``
            with ``reason="below_threshold"``; when True, they return a
            ``_LinkedSpan`` with ``status=NO_MATCH``.
        policy: Policy already selected for this hit's pack, if available.
        failures: Collects lookup failures, including those of a span that is
            dropped after its lookup.

    Returns:
        ``_LinkedSpan`` on RESOLVED, AMBIGUOUS, or NIL (when ``include_nil``);
        ``DroppedSpan`` on sentinel-block, short-input block, a failed
        lookup, or below-threshold when ``include_nil=False``.
    """
    from resolvekit.core.parse.result import DroppedSpan

    ctx = gate_span(
        hit,
        backend=backend,
        base_context=base_context,
        ctx_cache=ctx_cache,
        policy=policy,
        entity_types=entity_types,
    )
    if isinstance(ctx, DroppedSpan):
        return ctx

    # Resolve via backend (full pipeline; result carries live _explainer weakref).
    result = (
        backend._resolve_one(hit.surface, context=ctx)
        if deadline is None
        else backend._resolve_one(hit.surface, context=ctx, deadline=deadline)
    )
    return finish_span(
        hit,
        result,
        confidence_threshold=confidence_threshold,
        include_nil=include_nil,
        failures=failures,
    )


def gate_span(
    hit: _RawHit,
    *,
    backend: ParseBackend,
    base_context: ResolutionContext | None,
    ctx_cache: dict,
    policy: ParsePolicy | None = None,
    entity_types: frozenset[str] | None = None,
) -> ResolutionContext | DroppedSpan:
    """Return the context to link *hit* in, or the gate that rejects it."""
    from resolvekit.core.util.sentinel import DEFAULT_BLOCKLIST

    def _dropped(reason: str) -> DroppedSpan:
        return dropped_span(hit, reason)

    # Sentinel gate: block hard-coded non-entities.
    if DEFAULT_BLOCKLIST.is_blocked(hit.surface):
        return _dropped("sentinel")

    # Deny-list gate: block multi-language function words and common-noun
    # collisions (e.g., "the", "island").  Casefolded membership check, but
    # all-caps ASCII surfaces (potential codes) skip this gate.
    if _is_ordinary_word(hit.surface):
        return _dropped("deny_list")

    # Case-sensitive code channel: code-shaped patterns (short single-case aliases) are
    # admitted only when the surface is all-uppercase ASCII.  "AND" (Andorra) →
    # admitted; "and" / "And" → code_case_mismatch.  The deny-list owns function
    # words; the code channel owns ISO/org acronyms.
    if hit.code_shaped and not (
        hit.surface.isascii() and hit.surface == hit.surface.upper()
    ):
        return _dropped("code_case_mismatch")

    # "found" is the ordinary word; "Found" is how the agency's name is stored.
    # The code channel above already decides short codes.
    if hit.ordinary_word and not hit.code_shaped:
        return _dropped("deny_list")

    if entity_types is None:
        entity_types = _entity_types_from_ids(hit.entity_ids, backend, hit.pack_id)
    ctx = _intern_context(
        base_context=base_context,
        entity_types=entity_types,
        ctx_cache=ctx_cache,
        pack_id=hit.pack_id,
    )

    policy = policy if policy is not None else parse_policy_for(backend, hit.pack_id)
    if policy.blocks_short_input and policy.blocks_short_input(hit.surface, ctx):
        return _dropped("short_input")
    return ctx


def finish_span(
    hit: _RawHit,
    result: ResolutionResult,
    *,
    confidence_threshold: float | None,
    include_nil: bool,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None = None,
) -> _LinkedSpan | DroppedSpan:
    """Turn the decision for a mention into a link, a NIL or a dropped span."""
    from resolvekit.core.model.result import ReasonCode, ResolutionStatus
    from resolvekit.core.parse.detect import _LinkedSpan

    def _dropped(reason: str) -> DroppedSpan:
        return dropped_span(hit, reason)

    # Record lookup failures even when a confidence, display or overlap policy
    # later hides the span.
    if failures is not None:
        _record_failures(hit.pack_id, result, failures)

    # A timeout or store error decides nothing about the mention, so it is
    # neither a link nor a NIL.
    if result.status is ResolutionStatus.ERROR:
        return _dropped(
            "matcher_failed"
            if ReasonCode.MATCHER_FAILED in result.reasons
            else "lookup_failed"
        )

    # Apply confidence_threshold override when supplied by caller.  The resolver
    # applies its built-in threshold; an explicit override enforces a stricter
    # floor (caller's threshold > pack's built-in).
    if (
        confidence_threshold is not None
        and result.confidence is not None
        and result.status == ResolutionStatus.RESOLVED
        and result.confidence < confidence_threshold
    ):
        from resolvekit.core.model.result import ResolutionResult

        previous = result
        result = ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            confidence=result.confidence,
            candidates=result.candidates,
            reasons=(ReasonCode.BELOW_CONFIDENCE_THRESHOLD,),
            query_text=result.query_text,
        )
        # Keep pack failures from the normal decision through the demotion.
        result._pack_failures = previous._pack_failures

    # Map result to _LinkedSpan or DroppedSpan.
    if result.status == ResolutionStatus.NO_MATCH:
        if not include_nil:
            return _dropped("below_threshold")
        # NIL span — surfaced only when include_nil=True.
        return _LinkedSpan(
            start=hit.start,
            end=hit.end,
            surface=hit.surface,
            entity_ids=hit.entity_ids,
            pack_id=hit.pack_id,
            result=result,
            status=result.status,
            confidence=result.confidence,
            entity_id=None,
            entity_type=None,
        )

    # RESOLVED or AMBIGUOUS.
    entity_type: str | None = None
    if result.entity_id:
        # A preferred type can win a tie from behind the first candidate.
        entity_type = next(
            (
                c.entity_type
                for c in result.candidates
                if c.entity_id == result.entity_id
            ),
            None,
        )

    # Continent type-scope gate: drop spans resolved to broad geographic
    # groupings (geo.continent, geo.continental_union) — these rarely represent
    # intended parse mentions.  NIL spans exit earlier; non-continent types pass.
    if _EXCLUDE_CONTINENTS and entity_type in _CONTINENT_TYPES:
        return _dropped("continent_excluded")

    return _LinkedSpan(
        start=hit.start,
        end=hit.end,
        surface=hit.surface,
        entity_ids=hit.entity_ids,
        pack_id=hit.pack_id,
        result=result,
        status=result.status,
        confidence=result.confidence,
        entity_id=result.entity_id,
        entity_type=entity_type,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def dropped_span(hit: _RawHit, reason: str) -> DroppedSpan:
    from resolvekit.core.parse.result import DroppedSpan

    return DroppedSpan(
        surface=hit.surface,
        start=hit.start,
        end=hit.end,
        pack_id=hit.pack_id,
        reason=reason,
    )


def _is_ordinary_word(surface: str) -> bool:
    from resolvekit.core.parse.denylist import is_denied

    return is_denied(surface) and not (surface.isascii() and surface.isupper())


def names_an_entity(hit: _RawHit) -> bool:
    """Whether an exact hit reads as a name, even if parse() does not emit it.

    "of", "and" and "per" hit stored codes and aliases without naming anything,
    so a misspelt name may span them. A continent or a type the caller did not
    ask for is still a name.
    """
    if hit.surface.isascii() and hit.surface.isupper():
        return True
    return (
        not hit.code_shaped
        and len(hit.surface) > _SHORT_ALPHA_MAX_LEN
        and not _is_ordinary_word(hit.surface)
    )


def _record_failures(
    pack_id: str,
    result: ResolutionResult,
    failures: list[tuple[str, tuple[ReasonCode, ...]]],
) -> None:
    from resolvekit.core.model.result import ReasonCode, ResolutionStatus

    failures.extend(result._pack_failures)
    if (
        result.status is ResolutionStatus.ERROR and not result._pack_failures
    ) or ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons:
        failures.append((pack_id, result.reasons))


def _entity_types_from_ids(
    entity_ids: list[str],
    backend: ParseBackend,
    pack_id: str,
) -> frozenset[str]:
    """Derive entity types for a set of entity ids.

    Tries the store first (authoritative).  Falls back to prefix extraction
    from the entity_id scheme (``"geo.country/KEN"`` → ``"geo.country"``;
    ``"country/KEN"`` → ``"geo.country"`` via prefix heuristic for the geo pack)
    when the store lookup is unavailable.

    The entity_types set is used to unlock the short-input gate: passing
    ``entity_types=frozenset({"geo.country"})`` in the context tells the
    geo sources to allow short ISO codes that they would otherwise suppress.
    """
    types: set[str] = set()
    try:
        store = backend.store_for(pack_id)
    except (ValueError, AttributeError):
        store = None

    for eid in entity_ids:
        if store is not None:
            entity = store.get_entity(eid)
            if entity is not None:
                types.add(entity.entity_type)
                continue
        # Fallback: extract type from id prefix.
        # Common schemes: "geo.country/KEN" or "country/KEN" (geo pack).
        if "/" in eid:
            prefix = eid.split("/")[0]
            if "." in prefix:
                types.add(prefix)
            else:
                types.add(f"{pack_id}.{prefix}")

    return frozenset(types)


def _intern_context(
    *,
    base_context: ResolutionContext | None,
    entity_types: frozenset[str],
    ctx_cache: dict,
    pack_id: str | None = None,
) -> ResolutionContext:
    """Reuse the validated scope of repeated mentions within one document."""
    from resolvekit.core.model.query import ResolutionContext, _SpanContext

    key = (pack_id, entity_types, base_context._cache_key() if base_context else None)
    if key not in ctx_cache:
        values = base_context.model_dump() if base_context else {}
        values["entity_types"] = entity_types
        ctx_cache[key] = (
            _SpanContext(detected_pack=pack_id, **values)
            if pack_id is not None
            else ResolutionContext(**values)
        )
    return ctx_cache[key]


__all__ = [
    "MentionMatchers",
    "ParseBackend",
    "dropped_span",
    "finish_span",
    "gate_span",
    "link_span",
    "names_an_entity",
]
