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
import warnings
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Iterator

    from resolvekit.core.model.matcher_answers import RowAnswers
    from resolvekit.core.model.query import ResolutionContext
    from resolvekit.core.model.result import ReasonCode, ResolutionResult
    from resolvekit.core.parse.automaton import _RawHit
    from resolvekit.core.parse.detect import _LinkedSpan
    from resolvekit.core.parse.link import MentionMatchers, ParseBackend
    from resolvekit.core.parse.result import DroppedSpan, ParsedEntity

_PACKAGE = str(Path(__file__).parents[2])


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
    5. ``link_span`` each hit → ``_LinkedSpan | DroppedSpan``.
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
    steps = _parse_steps(
        raw,
        backend=backend,
        domain=domain,
        context=context,
        confidence_threshold=confidence_threshold,
        include_nil=include_nil,
        correct_spelling=correct_spelling,
        row_idx=row_idx,
        deadline=deadline,
        failures=failures,
    )
    [parsed] = _run_steps([steps], matchers=None, failures=failures)
    return parsed


class _Questions(NamedTuple):
    """Mentions of one document that wait for the custom matchers."""

    exact: bool
    texts: list[str]


# Work on one document that stops at each set of questions. ``_run_steps`` sends
# the answers, or None when the call has run out of time.
type _Steps[T] = Generator[_Questions, list[RowAnswers] | None, T]


@dataclass(slots=True)
class _Mention:
    """A gated mention on its way through the custom matchers.

    Attributes:
        hit: The detected mention.
        context: The filters that detection gave it.
        include_nil: Whether an unlinked mention is reported.
        corrected_to: The entity a misspelt name leads to, or None for an exact
            mention. A link to any other entity is not reported.
        result: The decision before ``confidence_threshold``.
        outcome: What the document reports, or None if time ran out first.
    """

    hit: _RawHit
    context: ResolutionContext
    include_nil: bool
    corrected_to: str | None = None
    result: ResolutionResult | None = None
    outcome: _LinkedSpan | DroppedSpan | None = None


def _parse_steps(
    raw: str,
    *,
    backend: ParseBackend,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    confidence_threshold: float | None,
    include_nil: bool,
    correct_spelling: bool,
    row_idx: int | None,
    deadline: float | None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None,
    matchers: MentionMatchers | None = None,
) -> _Steps[tuple[list[ParsedEntity], list[DroppedSpan]]]:
    """Parse one document as ``parse_one`` does, asking *matchers* if given.

    Without matchers every mention is linked as soon as it is found, and the
    generator returns without yielding.
    """
    from resolvekit.core.model.result import ReasonCode
    from resolvekit.core.parse.automaton import build_or_get_automaton, select_in_scope
    from resolvekit.core.parse.detect import arbitrate_cross_pack
    from resolvekit.core.parse.link import gate_span, link_span, names_an_entity
    from resolvekit.core.parse.result import DroppedSpan, ParsedEntity
    from resolvekit.core.registry.parsing import parse_policy_for

    if not raw or not raw.strip():
        return [], []

    # Step 1: route packs.
    target_packs = _resolve_target_packs(domain, backend)

    # Step 4: context intern cache (scoped to this call, not shared across rows).
    ctx_cache: dict = {}

    # What became of each hit, in detection order.
    spans: list[_LinkedSpan | DroppedSpan | _Mention] = []
    exact_hits: list[_RawHit] = []
    entity_types_hint = context.entity_types if context else None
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
        hits = automaton.find(raw, overlapping=bool(entity_types_hint))
        if not hits:
            continue
        if correct_spelling:
            exact_hits.extend(hits)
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
            hits = select_in_scope(eligible, excluded)
        for hit in hits:
            if _expired(deadline, failures, pack_id):
                break
            kinds = frozenset(types[eid] for eid in hit.entity_ids if eid in types)
            if matchers is None:
                spans.append(
                    link_span(
                        hit,
                        backend=backend,
                        base_context=context,
                        confidence_threshold=confidence_threshold,
                        ctx_cache=ctx_cache,
                        include_nil=include_nil,
                        policy=policy,
                        deadline=deadline,
                        entity_types=kinds,
                        failures=failures,
                    )
                )
                continue
            gated = gate_span(
                hit,
                backend=backend,
                base_context=context,
                ctx_cache=ctx_cache,
                policy=policy,
                entity_types=kinds,
            )
            spans.append(
                gated
                if isinstance(gated, DroppedSpan)
                else _Mention(hit, gated, include_nil)
            )

    if matchers is not None:
        yield from _link_mentions(
            [span for span in spans if isinstance(span, _Mention)],
            matchers=matchers,
            confidence_threshold=confidence_threshold,
            deadline=deadline,
            failures=failures,
        )

    if correct_spelling:
        corrected = yield from _link_misspelt(
            raw,
            taken={(span.start, span.end) for span in _linked(spans)}
            | {(hit.start, hit.end) for hit in exact_hits if names_an_entity(hit)},
            target_packs=target_packs,
            backend=backend,
            context=context,
            confidence_threshold=confidence_threshold,
            ctx_cache=ctx_cache,
            deadline=deadline,
            failures=failures,
            matchers=matchers,
        )
        spans.extend(corrected)

    if matchers is not None:
        yield from _suggest_links(
            [span for span in spans if isinstance(span, _Mention)],
            matchers=matchers,
            confidence_threshold=confidence_threshold,
            deadline=deadline,
            failures=failures,
        )

    # Step 7: cross-pack arbitration.
    arbitrated = arbitrate_cross_pack(_linked(spans))
    dropped_spans = [
        span for span in map(_outcome, spans) if isinstance(span, DroppedSpan)
    ]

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


def _outcome(
    span: _LinkedSpan | DroppedSpan | _Mention,
) -> _LinkedSpan | DroppedSpan | None:
    return span.outcome if isinstance(span, _Mention) else span


def _linked(
    spans: Iterable[_LinkedSpan | DroppedSpan | _Mention],
) -> list[_LinkedSpan]:
    from resolvekit.core.parse.detect import _LinkedSpan

    return [span for span in map(_outcome, spans) if isinstance(span, _LinkedSpan)]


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
    matchers: MentionMatchers | None,
) -> _Steps[list[_LinkedSpan | DroppedSpan | _Mention]]:
    """Find and link misspelt names between the exact mentions in *taken*.

    ``resolve()`` judges each one again, under the caller's context and
    threshold. A correction stands only when it leads to the same entity.
    """
    from resolvekit.core.model.result import ReasonCode
    from resolvekit.core.parse.automaton import _RawHit
    from resolvekit.core.parse.link import gate_span, link_span
    from resolvekit.core.parse.result import DroppedSpan
    from resolvekit.core.parse.spelling import build_or_get_index
    from resolvekit.core.registry.parsing import parse_policy_for

    occupied = set(taken)
    spans: list[_LinkedSpan | DroppedSpan | _Mention] = []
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
        found: list[_LinkedSpan | DroppedSpan | _Mention] = []
        for item in index.find(raw, taken=occupied):
            if _expired(deadline, failures, pack_id):
                break
            hit = _RawHit(
                start=item.start,
                end=item.end,
                surface=item.surface,
                entity_ids=[item.entity_id],
                pack_id=pack_id,
            )
            if matchers is None:
                outcome = link_span(
                    hit,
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
                found.append(_confirm(hit, outcome, item.entity_id))
                continue
            gated = gate_span(
                hit,
                backend=backend,
                base_context=context,
                ctx_cache=ctx_cache,
                policy=policy,
                entity_types=types,
            )
            found.append(
                gated
                if isinstance(gated, DroppedSpan)
                else _Mention(hit, gated, False, corrected_to=item.entity_id)
            )
        if matchers is not None:
            yield from _link_mentions(
                [span for span in found if isinstance(span, _Mention)],
                matchers=matchers,
                confidence_threshold=confidence_threshold,
                deadline=deadline,
                failures=failures,
            )
        occupied.update((span.start, span.end) for span in _linked(found))
        spans.extend(found)
    return spans


def _confirm(
    hit: _RawHit, outcome: _LinkedSpan | DroppedSpan, corrected_to: str
) -> _LinkedSpan | DroppedSpan:
    """Keep the link of a misspelt name only if it leads to the same entity."""
    from resolvekit.core.parse.link import dropped_span
    from resolvekit.core.parse.result import DroppedSpan

    if isinstance(outcome, DroppedSpan):
        return outcome
    if outcome.entity_id == corrected_to:
        return outcome._replace(is_spelling_correction=True)
    return dropped_span(hit, "spelling_unconfirmed")


# ---------------------------------------------------------------------------
# Custom matchers
# ---------------------------------------------------------------------------


def _link_mentions(
    mentions: list[_Mention],
    *,
    matchers: MentionMatchers,
    confidence_threshold: float | None,
    deadline: float | None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None,
) -> _Steps[None]:
    """Ask the exact matchers about the mentions, then link each of them."""
    if not mentions:
        return
    answers = yield _Questions(True, [mention.hit.surface for mention in mentions])
    if answers is None:
        return
    for mention, answer in zip(mentions, answers, strict=True):
        if _expired(deadline, failures, mention.hit.pack_id):
            return
        result = matchers.link(
            mention.hit.surface, context=mention.context, answers=answer
        )
        _decide(mention, result, confidence_threshold, failures)


def _suggest_links(
    mentions: list[_Mention],
    *,
    matchers: MentionMatchers,
    confidence_threshold: float | None,
    deadline: float | None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None,
) -> _Steps[None]:
    """Ask the inexact matchers about the mentions that are still open.

    Their answers are combined with the link that each mention already has.
    """
    mentions = _open_mentions(mentions)
    if not mentions:
        return
    answers = yield _Questions(False, [mention.hit.surface for mention in mentions])
    if answers is None:
        return
    for mention, answer in zip(mentions, answers, strict=True):
        if answer.decide_nothing:
            continue
        if _expired(deadline, failures, mention.hit.pack_id):
            return
        result = matchers.link(
            mention.hit.surface,
            context=mention.context,
            answers=answer,
            built=mention.result,
        )
        # The failures of the built-in lookup are recorded already.
        _decide(
            mention, result, confidence_threshold, failures if _failed(result) else None
        )


def _decide(
    mention: _Mention,
    result: ResolutionResult,
    confidence_threshold: float | None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None,
) -> None:
    from resolvekit.core.parse.link import finish_span

    outcome = finish_span(
        mention.hit,
        result,
        confidence_threshold=confidence_threshold,
        include_nil=mention.include_nil,
        failures=failures,
    )
    if mention.corrected_to is not None:
        outcome = _confirm(mention.hit, outcome, mention.corrected_to)
    mention.result, mention.outcome = result, outcome


def _open_mentions(mentions: list[_Mention]) -> list[_Mention]:
    """Return the mentions that a suggestion can still link.

    A mention is closed when it is linked, when it is ambiguous between entities
    that share its name, when an exact matcher answered, or when its lookup
    failed. It is also closed when another link or ambiguity overlaps it, since a
    suggestion loses to both. A corrected spelling stays open after its link,
    because the text as typed is not a stored name.
    """
    settled = [mention for mention in mentions if _is_settled(mention)]
    starts = sorted(mention.hit.start for mention in settled)
    ends = sorted(mention.hit.end for mention in settled)
    still_open = []
    for mention in mentions:
        result = mention.result
        if result is None or _failed(result):
            continue
        if result._matcher_answers is not None and result._matcher_answers.answers:
            continue
        is_settled = _is_settled(mention)
        if (
            is_settled
            and mention.corrected_to is None
            and not (result.is_ambiguous and not _shares_name(mention.hit, result))
        ):
            continue
        overlapping = bisect_left(starts, mention.hit.end) - bisect_right(
            ends, mention.hit.start
        )
        if overlapping == is_settled:  # Only the mention itself, or none.
            still_open.append(mention)
    return still_open


def _failed(result: ResolutionResult) -> bool:
    from resolvekit.core.model.result import ResolutionStatus

    return result.status is ResolutionStatus.ERROR


def _is_settled(mention: _Mention) -> bool:
    """Whether a mention is linked or ambiguous, reported or not."""
    from resolvekit.core.model.result import ResolutionStatus
    from resolvekit.core.parse.result import DroppedSpan

    outcome = mention.outcome
    if isinstance(outcome, DroppedSpan):
        return outcome.reason == "continent_excluded"
    return outcome is not None and outcome.status is not ResolutionStatus.NO_MATCH


def _shares_name(hit: _RawHit, result: ResolutionResult) -> bool:
    """Whether an ambiguous result lists several owners of the detected name."""
    listed = {
        candidate.entity_id
        for candidate in (*result.candidates, *result._unlisted_exact)
    }
    return len(listed.intersection(hit.entity_ids)) > 1


def _run_steps[T](
    documents: Iterable[_Steps[T]],
    *,
    matchers: MentionMatchers | None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None,
) -> list[T]:
    """Finish every document, asking the matchers about all of them together.

    Exact matchers come first, so that the inexact ones are asked once every
    document has the links it can have without them.
    """
    done: dict[int, T] = {}
    waiting: dict[int, tuple[_Steps[T], _Questions]] = {}

    def advance(index: int, steps: _Steps[T], answers: list[RowAnswers] | None) -> None:
        try:
            waiting[index] = steps, steps.send(answers)
        except StopIteration as finished:
            waiting.pop(index, None)
            done[index] = finished.value

    for index, steps in enumerate(documents):
        advance(index, steps, None)
    while waiting:
        assert matchers is not None
        exact = any(questions.exact for _, questions in waiting.values())
        turn = [
            (index, steps, questions.texts)
            for index, (steps, questions) in waiting.items()
            if questions.exact is exact
        ]
        try:
            answers = iter(
                matchers.ask(
                    [text for _, _, texts in turn for text in texts], exact=exact
                )
            )
        except TimeoutError:
            answers = None
            _record_timeout(failures, "parse")
        for index, steps, texts in turn:
            advance(
                index,
                steps,
                None if answers is None else [next(answers) for _ in texts],
            )
    return [done[index] for index in sorted(done)]


def _warn_lost(documents: Iterable[tuple[Any, list[DroppedSpan]]]) -> None:
    """Warn once with the number of mentions that a failed matcher took away."""
    lost = sum(
        len({(s.start, s.end) for s in dropped if s.reason == "matcher_failed"})
        for _, dropped in documents
    )
    if lost:
        warnings.warn(
            f"{lost} mention(s) dropped because a custom matcher failed; "
            "see dropped_spans and the log",
            UserWarning,
            skip_file_prefixes=(_PACKAGE,),
        )


def _expired(
    deadline: float | None,
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None,
    pack: str,
) -> bool:
    """Check between units of work, keeping completed results intact."""
    if deadline is None or time.monotonic() < deadline:
        return False
    _record_timeout(failures, pack)
    return True


def _record_timeout(
    failures: list[tuple[str, tuple[ReasonCode, ...]]] | None, pack: str
) -> None:
    from resolvekit.core.model.result import ReasonCode

    if failures is not None:
        failures.append((pack, (ReasonCode.TIMEOUT,)))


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
    matchers: MentionMatchers | None = None,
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
        matchers: The resolver's custom matchers, if any. Every row is read
            before they are asked, so that a text in many rows is sent once.

    Returns:
        ``(entities, dropped_spans)`` with all rows concatenated.
        Each entity carries its ``row_idx`` for identification.
    """
    all_entities: list = []
    all_dropped: list = []

    def rows() -> Iterator[_Steps[tuple[list[ParsedEntity], list[DroppedSpan]]]]:
        for i, raw in enumerate(values):
            if _expired(deadline, failures, "parse"):
                break
            yield _parse_steps(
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
                matchers=matchers,
            )

    documents = _run_steps(rows(), matchers=matchers, failures=failures)
    _warn_lost(documents)
    for entities, dropped in documents:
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
