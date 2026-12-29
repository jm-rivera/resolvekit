"""Span linking: gate a detected ``_RawHit``, and turn its match into a span.

1. ``gate_span`` rejects ordinary words, wrongly cased codes and short input as a
   ``DroppedSpan``. Any other hit gets a ``ResolutionContext`` that pins the pack
   domain and supplies entity_types, which lets short input pass the short-input
   gate.
2. The engine matches the span with ``backend._resolve_one(...)``, which runs the
   full pipeline and returns a ``ResolutionResult`` with a live ``_explainer``
   weakref.
3. ``finish_span`` returns a ``_LinkedSpan`` for a RESOLVED or AMBIGUOUS result.
   A RESOLVED result below the caller's score threshold counts as NO_MATCH.
   A NO_MATCH result becomes a NIL ``_LinkedSpan`` when ``include_nil`` is True
   and a ``DroppedSpan`` otherwise. Failed lookups, links to a type in
   ``ParsePolicy.excluded_types`` and mentions that a custom capability rejects are
   dropped.

A name typed without its accents carries the stored names it stands for. The pack
links their owners under the caller's scope, whatever else the text as typed would
match. The engine reports the link as a spelling correction.

Contexts are interned within one call. The resolver cache keys by value.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from resolvekit.core.engine.name_lookup import has_user_alias_hit
from resolvekit.core.parse.automaton import _SHORT_ALPHA_MAX_LEN

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from resolvekit.core.model.capability_answers import MentionScope, RowAnswers
    from resolvekit.core.model.query import ResolutionContext
    from resolvekit.core.model.result import ReasonCode, ResolutionResult
    from resolvekit.core.parse.automaton import _RawHit
    from resolvekit.core.parse.detect import _LinkedSpan
    from resolvekit.core.parse.result import DroppedSpan
    from resolvekit.core.registry import ParsePolicy
    from resolvekit.core.store.interface import EntityStore
    from resolvekit.core.util.normalization import TextNormalizer
    from resolvekit.core.util.sentinel import SentinelBlocklist


@runtime_checkable
class ParseBackend(Protocol):
    """What the parse, link and engine modules need from a resolver."""

    def _resolve_one(
        self,
        text: str,
        *,
        context: ResolutionContext | None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        """Resolve *text* and return a ``ResolutionResult`` with ``_explainer`` set.

        The ``_explainer`` weakref makes ``result.explain()`` work on the span.
        The entity is not loaded.
        """
        ...

    @property
    def pack_normalizers(self) -> dict[str, TextNormalizer]:
        """Per-pack ``TextNormalizer`` instances keyed by pack ID."""
        ...

    @property
    def _sentinel_blocklist(self) -> SentinelBlocklist | None:
        """The texts that never match, or None when nothing is blocked."""
        ...

    @property
    def available_packs(self) -> frozenset[str]:
        """Set of valid pack IDs this backend has loaded."""
        ...

    def store_for(self, pack_id: str) -> EntityStore:
        """Return the ``EntityStore`` backing the given pack.

        Raises:
            ValueError: If the pack has no store.
        """
        ...

    def data_version_summary(self) -> str:
        """Opaque data-version string (e.g. ``"2026.06"``), or empty string."""
        ...


class MentionCapabilities(Protocol):
    """The custom capabilities of one call, as ``parse_documents`` uses them."""

    @property
    def overrides(self) -> bool:
        """Whether an answer can win over the blocklist."""
        ...

    def ask(
        self, mentions: Sequence[tuple[str, MentionScope]], *, exact: bool
    ) -> Iterator[RowAnswers]:
        """Yield the answers for each mention.

        A text is sent once in the whole call for each scope that it has.

        A batch is sent when an answer from it is needed.

        Raises:
            TimeoutError: If a call has to start after the deadline.
        """
        ...

    def rerank(
        self,
        mentions: Sequence[
            tuple[str, ResolutionContext, MentionScope, RowAnswers, ResolutionResult]
        ],
    ) -> Iterator[RowAnswers]:
        """Ask the rerankers about the candidates of each mention.

        Each mention is its text, the context that it is matched in, the scope of the
        call, the answers it has and its match. The answers come back with those of
        the rerankers.

        Raises:
            TimeoutError: If a call has to start after the deadline.
        """
        ...

    def match(self, text: str, *, context: ResolutionContext) -> ResolutionResult:
        """Return the built-in match, without asking the capabilities."""
        ...

    def combine(
        self,
        text: str,
        *,
        context: ResolutionContext,
        answers: RowAnswers,
        built: ResolutionResult,
    ) -> ResolutionResult:
        """Combine *answers* with *built*, the match that the mention has."""
        ...


def gate_span(
    hit: _RawHit,
    *,
    backend: ParseBackend,
    base_context: ResolutionContext | None,
    ctx_cache: dict,
    policy: ParsePolicy,
    entity_types: frozenset[str],
    ask_blocked: bool,
) -> ResolutionContext | DroppedSpan:
    """Return the context to link *hit* in, or the gate that rejects it.

    Args:
        hit: Raw detection from ``PackAutomaton.find()``.
        backend: The resolver, as a ``ParseBackend``.
        base_context: Caller-supplied ``context=`` arg; country/as_of/parent_ids
            are preserved alongside the eligible automaton types.
        ctx_cache: Intern map of the call. Same-typed spans share one context.
        policy: The parse policy of the hit's pack.
        entity_types: Types of the hit's entities. They let short input pass the
            short-input gate.
        ask_blocked: Whether a capability can answer for a blocklisted text. Such a
            text passes every gate, and ``finish_span`` drops it if none did.
    """
    blocklist = backend._sentinel_blocklist
    blocked = blocklist is not None and blocklist.is_blocked(hit.surface)
    reason = "sentinel" if blocked else _unlinkable(hit)
    if reason is not None and not (blocked and ask_blocked):
        return dropped_span(hit, reason)
    ctx = _intern_context(
        base_context=base_context,
        entity_types=entity_types,
        ctx_cache=ctx_cache,
        pack_ids=frozenset({hit.pack_id}),
        detected_names=hit.stored_names,
    )
    if (
        not blocked
        and policy.blocks_short_input
        and policy.blocks_short_input(hit.surface, ctx)
    ):
        return dropped_span(hit, "short_input")
    return ctx


def _unlinkable(hit: _RawHit) -> str | None:
    """Return why the text of a hit is not read as a name, or None if it is."""
    # All-capital ASCII text may be a code, so it skips the deny list.
    if _is_ordinary_word(hit.surface):
        return "deny_list"
    # A code-shaped name, such as "AND" for Andorra, links only when the text is
    # all-capital ASCII. "and" and "And" do not.
    if hit.code_shaped:
        capitals = hit.surface.isascii() and hit.surface == hit.surface.upper()
        return None if capitals else "code_case_mismatch"
    # "found" is the ordinary word. "Found" is how the agency's name is stored.
    return "deny_list" if hit.ordinary_word else None


def shared_context(
    contexts: Sequence[ResolutionContext], ctx_cache: dict
) -> ResolutionContext:
    """Return the scope of a name that several packs detected."""
    from resolvekit.core.model.query import _SpanContext

    spans = [context for context in contexts if isinstance(context, _SpanContext)]
    return _intern_context(
        base_context=spans[0],
        entity_types=frozenset().union(*(span.entity_types or () for span in spans)),
        ctx_cache=ctx_cache,
        pack_ids=frozenset().union(*(span.detected_packs for span in spans)),
    )


def finish_span(
    hit: _RawHit,
    result: ResolutionResult,
    *,
    backend: ParseBackend,
    min_score: float | None,
    include_nil: bool,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None = None,
) -> _LinkedSpan | DroppedSpan:
    """Turn the decision for a mention into a link, a NIL or a dropped span.

    Args:
        hit: The detected mention.
        result: Its match.
        backend: The resolver, as a ``ParseBackend``.
        min_score: Minimum calibrated score for RESOLVED.  ``None``
            uses the pack's built-in threshold (the resolver applies it).
        include_nil: When False, below-threshold spans return ``DroppedSpan``
            with ``reason="below_threshold"``; when True, they return a
            ``_LinkedSpan`` with ``status=NO_MATCH``.
        failures: Collects lookup failures, including those of a span that is
            dropped after its lookup.
    """
    from resolvekit.core.model.result import ReasonCode, ResolutionStatus
    from resolvekit.core.parse.detect import _LinkedSpan
    from resolvekit.core.registry.parsing import parse_policy_for

    def _dropped(reason: str) -> DroppedSpan:
        return dropped_span(hit, reason)

    # Record lookup failures even when a score, display or overlap policy
    # later hides the span.
    if failures is not None:
        _record_failures(hit.pack_id, result, failures)

    # The resolver has applied the pack's threshold, so the caller's threshold
    # can only be stricter.
    refused = (
        min_score is not None
        and result.score is not None
        and result.status == ResolutionStatus.RESOLVED
        and result.score < min_score
    )

    # A timeout or a failed search decides nothing about the mention, so it is
    # neither a link nor a NIL. What failed could have beaten a refused match.
    if result.status is ResolutionStatus.ERROR or (refused and result._pack_failures):
        return _dropped(
            "capability_failed"
            if ReasonCode.CAPABILITY_FAILED in result.reasons
            else "lookup_failed"
        )

    for reason, dropped_as in (
        (ReasonCode.CAPABILITY_REJECTED, "capability_rejected"),
        (ReasonCode.SENTINEL_BLOCKED, "sentinel"),
    ):
        if reason in result.reasons:
            return _dropped(dropped_as)

    if refused:
        from resolvekit.core.model.result import ResolutionResult

        result = ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            score=result.score,
            candidates=result.candidates,
            reasons=(ReasonCode.BELOW_THRESHOLD,),
            query_text=result.query_text,
        )

    if result.status == ResolutionStatus.NO_MATCH:
        if not include_nil:
            return _dropped("below_threshold")
        return _LinkedSpan(
            start=hit.start,
            end=hit.end,
            surface=hit.surface,
            entity_ids=hit.entity_ids,
            pack_id=hit.pack_id,
            result=result,
            status=result.status,
            score=result.score,
            entity_id=None,
            entity_type=None,
            tie_rank=parse_policy_for(backend, hit.pack_id).tie_rank,
        )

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

    # Without the domain that detected it, a mention can link to another one.
    pack_id = result.pack_id or hit.pack_id
    policy = parse_policy_for(backend, pack_id)
    if entity_type in policy.excluded_types:
        return _dropped("continent_excluded")

    return _LinkedSpan(
        start=hit.start,
        end=hit.end,
        surface=hit.surface,
        entity_ids=hit.entity_ids,
        pack_id=pack_id,
        result=result,
        status=result.status,
        score=result.score,
        entity_id=result.entity_id,
        entity_type=entity_type,
        tie_rank=policy.tie_rank,
        yields_to_place=result._named_after is not None
        and not any(
            has_user_alias_hit(candidate, backend.store_for(hit.pack_id))
            for candidate in result.candidates
        ),
    )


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


def _intern_context(
    *,
    base_context: ResolutionContext | None,
    entity_types: frozenset[str],
    ctx_cache: dict,
    pack_ids: frozenset[str] = frozenset(),
    detected_names: tuple[str, ...] = (),
) -> ResolutionContext:
    """Reuse the validated scope of repeated mentions within one call."""
    from resolvekit.core.model.query import ResolutionContext, _SpanContext

    key = (
        pack_ids,
        detected_names,
        entity_types,
        base_context._cache_key() if base_context else None,
    )
    if key not in ctx_cache:
        values = base_context.model_dump() if base_context else {}
        values["entity_types"] = entity_types
        ctx_cache[key] = (
            _SpanContext(
                detected_packs=pack_ids, detected_names=detected_names, **values
            )
            if pack_ids
            else ResolutionContext(**values)
        )
    return ctx_cache[key]


__all__ = [
    "MentionCapabilities",
    "ParseBackend",
    "dropped_span",
    "finish_span",
    "gate_span",
    "names_an_entity",
]
