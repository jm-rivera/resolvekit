"""Span linking: gate a detected ``_RawHit``, and turn its match into a span.

1. ``gate_span`` rejects ordinary words, wrongly cased codes and short input as a
   ``DroppedSpan``. Any other hit gets a ``ResolutionContext`` that pins the pack
   domain and holds the types of the hit's entities, which lets short input pass
   the short-input gate.
2. The engine matches the span with ``backend._resolve_one(...)``, which runs the
   full pipeline and returns a ``ResolutionResult`` with a live ``_explainer``
   weakref.
3. ``finish_span`` returns a ``_LinkedSpan`` for a RESOLVED or AMBIGUOUS result.
   A RESOLVED result below the caller's score threshold counts as NO_MATCH.
   A NO_MATCH result becomes a NIL ``_LinkedSpan`` when ``include_nil`` is True
   and a ``DroppedSpan`` otherwise. Failed lookups, links to a type in
   ``ParsePolicy.excluded_types`` that the caller does not name, and mentions that a
   custom capability rejects are dropped.

A name typed without its accents carries the stored names it stands for. The pack
links their owners under the caller's scope, whatever else the text as typed would
match. The engine reports the link as a spelling correction.

Contexts are interned within one call. The resolver cache keys by value.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from resolvekit._core.parse.automaton import _SHORT_ALPHA_MAX_LEN

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence

    from resolvekit._core.engine.interfaces import ResolverBackend
    from resolvekit._core.model.capability_answers import MentionScope, RowAnswers
    from resolvekit._core.model.query import ResolutionContext
    from resolvekit._core.model.result import ReasonCode, ResolutionResult
    from resolvekit._core.parse.automaton import _RawHit
    from resolvekit._core.parse.detect import _LinkedSpan
    from resolvekit._core.parse.result import DroppedSpan
    from resolvekit._core.registry import ParsePolicy
    from resolvekit._core.util.sentinel import SentinelBlocklist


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
    def _runner(self) -> ResolverBackend:
        """The runner, which has the loaded packs and their stores."""
        ...

    @property
    def _sentinel_blocklist(self) -> SentinelBlocklist | None:
        """The texts that never match, or None when nothing is blocked."""
        ...

    def _parse_policy_for(self, pack_id: str) -> ParsePolicy:
        """Return the parse policy of a pack, with the resolver's normalizer."""
        ...

    def _summary_data_version(self) -> str | None:
        """Opaque data-version string (e.g. ``"2026.06"``), if any data has one."""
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
        base_context: Caller-supplied ``context=`` arg, whose fields are kept.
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
        detected_types=entity_types,
        ctx_cache=ctx_cache,
        pack_ids=frozenset({hit.pack_id}),
    )
    if (
        not blocked
        and policy.blocks_short_input
        and policy.blocks_short_input(hit.lookup_text or hit.surface, ctx)
    ):
        return dropped_span(hit, "short_input")
    return ctx


def _unlinkable(hit: _RawHit) -> str | None:
    """Return why the text of a hit is not read as a name, or None if it is."""
    # All-capital text may be a code, so it skips the deny list, unless the
    # words around it are in capitals too.
    if hit.word_in_capitals or _is_ordinary_word(hit):
        return "deny_list"
    # A code-shaped name, such as "AND" for Andorra, links only when the text is
    # all-capital. "and" and "And" do not.
    if hit.code_shaped:
        capitals = hit.surface == hit.surface.upper()
        return None if capitals else "code_case_mismatch"
    # "found" is the ordinary word. "Found" is how the agency's name is stored.
    return "deny_list" if hit.ordinary_word else None


def shared_context(
    contexts: Sequence[ResolutionContext], ctx_cache: dict
) -> ResolutionContext:
    """Return the scope of a name that several packs detected."""
    from resolvekit._core.model.query import _SpanContext

    spans = [context for context in contexts if isinstance(context, _SpanContext)]
    return _intern_context(
        base_context=spans[0],
        detected_types=frozenset().union(*(span.detected_types for span in spans)),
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
    asked_types: Collection[str] = (),
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None = None,
) -> _LinkedSpan | DroppedSpan:
    """Turn the decision for a mention into a link, a NIL or a dropped span.

    Args:
        hit: The detected mention.
        result: Its match.
        backend: The resolver, as a ``ParseBackend``.
        min_score: Minimum score for RESOLVED.  ``None`` accepts
            every match.
        include_nil: When False, spans that were not linked return ``DroppedSpan``
            with ``reason="below_threshold"``; when True, they return a
            ``_LinkedSpan`` with ``status=NO_MATCH``.
        asked_types: The types that the caller names. A mention of one of them is
            linked even if the pack leaves the type out.
        failures: Collects lookup failures, including those of a span that is
            dropped after its lookup.
    """
    from resolvekit._core.model.result import ReasonCode, ResolutionStatus
    from resolvekit._core.parse.detect import _LinkedSpan

    def _dropped(reason: str) -> DroppedSpan:
        return dropped_span(hit, reason)

    # Record lookup failures even when a score, display or overlap policy
    # later hides the span.
    if failures is not None:
        _record_failures(hit.pack_id, result, failures)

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
        from resolvekit._core.model.result import ResolutionResult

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
            tie_rank=backend._parse_policy_for(hit.pack_id).tie_rank,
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
    policy = backend._parse_policy_for(pack_id)
    if entity_type in policy.excluded_types and entity_type not in asked_types:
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
    )


def is_common_name(
    hit: _RawHit,
    span: _LinkedSpan,
    *,
    backend: ParseBackend,
) -> bool:
    """Whether the text of a mention is a common word that data lists as a name.

    One kind is the name of a national agency that leads to no single one, such as
    "ministry of health" without the country. Another is the name of a loaded country
    that data also gives to its agency. The third is the name of a small place in capitals,
    which is sooner an acronym: "SWIFT". The last is an ordinary word or a number that is
    also the name of a small place: "Tower".
    """
    from resolvekit._core.model.result import MatchTier, ReasonCode, ResolutionStatus

    result = span.result
    if ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY in result.reasons or _is_ordinary_name(
        hit, span, backend=backend
    ):
        return True
    if result.status is ResolutionStatus.NO_MATCH:
        return False
    if result.is_ambiguous:
        if result._names_own_record:
            return False
        is_common = backend._parse_policy_for(hit.pack_id).is_common_name
        candidates = {candidate.entity_id for candidate in result.candidates}
        return is_common is not None and is_common(hit.entity_ids, candidates)
    if (country := result._named_after) is not None and not result._names_own_record:
        for pack_id in backend._runner.available_packs:
            if backend._runner.store_for_domain(pack_id).get_entity(country):
                return True
    is_acronym = backend._parse_policy_for(span.pack_id).is_sooner_acronym
    return (
        is_acronym is not None
        and is_acronym(hit.surface, span.entity_type or "")
        and result.match_tier is not MatchTier.EXACT_CODE
        and not (result.candidates[0].matched_name or "").isupper()
    )


def _is_ordinary_name(
    hit: _RawHit, span: _LinkedSpan, *, backend: ParseBackend
) -> bool:
    """Whether the pack says that the text is sooner a word than one of its places."""
    from resolvekit._core.model.result import MatchTier, ResolutionStatus

    result = span.result
    is_ordinary = backend._parse_policy_for(span.pack_id).is_ordinary_word
    if (
        is_ordinary is None
        or result._names_own_record
        or result.status is ResolutionStatus.NO_MATCH
        or result.match_tier is MatchTier.EXACT_CODE
    ):
        return False
    owners = (
        [result.entity_id]
        if result.entity_id
        else [candidate.entity_id for candidate in result.candidates]
    )
    store = backend._runner.store_for_domain(span.pack_id)
    return is_ordinary(hit.surface, lambda: store.bulk_get_entities(owners).values())


def dropped_span(hit: _RawHit, reason: str) -> DroppedSpan:
    from resolvekit._core.parse.result import DroppedSpan

    return DroppedSpan(
        surface=hit.surface,
        start=hit.start,
        end=hit.end,
        pack_id=hit.pack_id,
        reason=reason,
    )


def _is_ordinary_word(hit: _RawHit) -> bool:
    from resolvekit._core.parse.denylist import is_denied

    return (
        is_denied(hit.surface, hit.entity_ids)
        and not hit.surface.isupper()
        and not hit.in_other_language
    )


def names_an_entity(hit: _RawHit) -> bool:
    """Whether an exact hit reads as a name, even if parse() does not emit it.

    "of", "and" and "per" hit stored codes and aliases without naming anything,
    so a misspelt name may span them. A continent or a type the caller did not
    ask for is still a name.
    """
    if hit.word_in_capitals:
        return False
    if hit.surface.isupper():
        return True
    return (
        not hit.code_shaped
        and len(hit.surface) > _SHORT_ALPHA_MAX_LEN
        and not _is_ordinary_word(hit)
    )


def _record_failures(
    pack_id: str,
    result: ResolutionResult,
    failures: list[tuple[str, tuple[ReasonCode, ...]]],
) -> None:
    from resolvekit._core.model.result import ResolutionStatus

    failures.extend(result._pack_failures)
    if result.status is ResolutionStatus.ERROR and not result._pack_failures:
        failures.append((pack_id, result.reasons))


def _intern_context(
    *,
    base_context: ResolutionContext | None,
    detected_types: frozenset[str],
    ctx_cache: dict,
    pack_ids: frozenset[str],
) -> ResolutionContext:
    """Reuse the validated scope of repeated mentions within one call."""
    from resolvekit._core.model.query import _SpanContext

    key = (
        pack_ids,
        detected_types,
        base_context._cache_key() if base_context else None,
    )
    if key not in ctx_cache:
        ctx_cache[key] = _SpanContext(
            detected_packs=pack_ids,
            detected_types=detected_types,
            **(base_context.model_dump() if base_context else {}),
        )._with_scopes(base_context._scopes if base_context else None)
    return ctx_cache[key]


__all__ = [
    "MentionCapabilities",
    "ParseBackend",
    "dropped_span",
    "finish_span",
    "gate_span",
    "is_common_name",
    "names_an_entity",
]
