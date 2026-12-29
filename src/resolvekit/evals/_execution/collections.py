"""One-call evidence for parse spans and ranked suggestions."""

from __future__ import annotations

from collections import Counter
from time import monotonic
from typing import TYPE_CHECKING

from resolvekit.core.api.query.context import _normalize_domain
from resolvekit.core.errors import UnknownDomainError
from resolvekit.core.linking.retired import replacement_of
from resolvekit.core.model import ResolutionContext
from resolvekit.evals._inputs.collections import (
    ParseCase,
    ParseExpectation,
    SuggestCase,
    SuggestExpectation,
)
from resolvekit.evals._inputs.resolution import Ambiguous, Resolved
from resolvekit.evals._inputs.values import capture
from resolvekit.evals._results.report import (
    Observation,
    SpanObservation,
    Status,
    SuggestionObservation,
)

if TYPE_CHECKING:
    from resolvekit import Resolver
    from resolvekit.evals._execution.matchers import AskedMatchers
    from resolvekit.evals._results.report import Label


def _over_budget(started: float | None, timeout: float | None, failures: tuple) -> bool:
    # Failed or truncated retrieval has its own evidence. A complete answer
    # can still exceed the latency limit during a non-preemptible operation.
    return (
        not failures
        and started is not None
        and timeout is not None
        and monotonic() - started >= timeout
    )


def parse_observation(
    resolver: Resolver, case: ParseCase, asked: AskedMatchers
) -> Observation:
    text = case.input
    assert isinstance(text, str)
    if case.timeout is not None:
        # Build this case's span index first, so that the budget measures
        # parsing and does not depend on which case runs first.
        resolver._parse_with_evidence(
            ".",
            domain=case._call_domain,
            context=case.context,
            to=None,
            confidence_threshold=None,
            include_nil=False,
        )
    started = monotonic() if case.timeout is not None else None
    parsed, context = resolver._parse_with_evidence(
        text,
        domain=case._call_domain,
        context=case.context,
        to=None,
        confidence_threshold=case.confidence_threshold,
        include_nil=True,
        timeout=case.timeout,
        matcher_call=asked.call(case),
    )
    over_budget = _over_budget(started, case.timeout, parsed._pack_failures)
    spans = []
    for span in parsed.entities:
        if (
            not 0 <= span.start < span.end <= len(text)
            or text[span.start : span.end] != span.surface
        ):
            raise ValueError(
                "parser returned offsets outside the original Unicode text"
            )
        status = Status(span.status.value)
        pack = span.resolution.pack_id
        entity = None
        if status is Status.RESOLVED:
            if pack is None or span.entity_id is None:
                raise ValueError("parser returned a link without a qualified identity")
            entity = Resolved(pack_id=pack, entity_id=span.entity_id)
        spans.append(
            SpanObservation(
                start=span.start, end=span.end, status=status, identity=entity
            )
        )
    return Observation(
        status=Status.PARSED,
        spans=tuple(spans),
        pack_failures=parsed._pack_failures,
        reasons=("parse_latency_budget_exceeded",) if over_budget else (),
        effective_context_evidence=_context_evidence(context),
        matchers=asked.used_by(case),
    )


def suggest_observation(resolver: Resolver, case: SuggestCase) -> Observation:
    prefix = case.input
    assert isinstance(prefix, str)
    domain = case._call_domain
    scope = _normalize_domain(domain)
    available = resolver.available_packs
    if scope is not None and (unknown := scope - available):
        error = UnknownDomainError(sorted(unknown), sorted(available))
        return Observation(
            status=Status.ERROR, reasons=("unknown_domain",), error_detail=str(error)
        )
    if not (available if scope is None else scope):
        return Observation(status=Status.ERROR, reasons=("empty_suggestion_scope",))
    entity_type = (
        list(case.entity_type)
        if isinstance(case.entity_type, tuple)
        else case.entity_type
    )
    started = monotonic() if case.timeout is not None else None
    suggestions, context, failures = resolver._suggest_with_evidence(
        prefix,
        top_k=case.top_k,
        domain=domain,
        entity_type=entity_type,
        context=case.context,
        to=None,
        fuzzy=case.fuzzy,
        timeout=case.timeout,
    )
    over_budget = _over_budget(started, case.timeout, failures)
    ranked = []
    for hit in suggestions:
        if hit.pack_id is None:
            raise ValueError("suggestion has no pack qualification")
        ranked.append(
            SuggestionObservation(
                identity=Resolved(pack_id=hit.pack_id, entity_id=hit.entity_id),
                ranking_quality=hit.ranking_quality,
                match_class=hit.match_class.value,
            )
        )
    return Observation(
        status=Status.SUGGESTED,
        reasons=("suggest_latency_budget_exceeded",) if over_budget else (),
        suggestions=tuple(ranked),
        effective_context_evidence=_context_evidence(context),
        pack_failures=(("suggest", failures),) if failures else (),
    )


def _context_evidence(context: ResolutionContext | None) -> str | None:
    return capture(context.model_dump()) if context is not None else None


def parse_spans(
    expected: ParseExpectation, observed: Observation
) -> tuple[SpanObservation, ...]:
    return tuple(
        span
        for span in observed.spans
        if span.status is not Status.ERROR
        # nil="ignore" covers every mention left without a link.
        and (expected.nil == "require" or span.status is Status.RESOLVED)
    )


def first_relevant(expected: SuggestExpectation, observed: Observation) -> int | None:
    relevant = set(expected.relevant)
    return next(
        (
            rank
            for rank, hit in enumerate(observed.suggestions, start=1)
            if hit.identity in relevant
        ),
        None,
    )


def grade_parse(
    expected: ParseExpectation, observed: Observation
) -> tuple[bool | None, str]:
    if "parse_latency_budget_exceeded" in observed.reasons:
        return None, "parse completed after its evaluation latency budget"
    if any(span.status is Status.ERROR for span in observed.spans):
        return None, "parser could not link every detected span"
    wanted = Counter(
        (
            span.start,
            span.end,
            span.identity,
            Status.RESOLVED if span.identity else Status.NO_MATCH,
        )
        for span in expected.spans
    )
    seen = Counter(
        (span.start, span.end, span.identity, span.status)
        for span in parse_spans(expected, observed)
    )
    if wanted != seen:
        if observed.pack_failures:
            return None, "parser could not link every detected span"
        missing = tuple((wanted - seen).elements())
        extra = tuple((seen - wanted).elements())
        return (
            False,
            f"expected spans missing: {missing!r}. Unexpected spans observed: {extra!r}",
        )
    return True, "all expected spans and links observed"


def grade_suggest(
    expected: SuggestExpectation, observed: Observation
) -> tuple[bool | None, str]:
    if "suggest_latency_budget_exceeded" in observed.reasons:
        return None, "suggestion completed after its evaluation latency budget"
    if not expected.relevant:
        if observed.suggestions:
            return (
                False,
                f"expected no suggestions. Observed {len(observed.suggestions)}",
            )
        return True, "negative prefix returned no suggestions"
    rank = first_relevant(expected, observed)
    if rank is not None and rank <= expected.k:
        return True, "relevant identity within required ranks"
    return (
        False,
        f"expected a relevant identity within rank {expected.k}. Observed first relevant rank {rank}",
    )


def describe(value: Resolved | None) -> str:
    return f"{value.pack_id}:{value.entity_id}" if value else "unqualified entity"


def absent_issue(entity: Resolved) -> str:
    issue = f"gold entity {describe(entity)} is absent from the catalogue"
    replacement = replacement_of(entity.entity_id)
    return issue if replacement is None else f"{issue}; its ID is now {replacement!r}"


def is_measurable(expected: Label, issues: tuple[str, ...]) -> bool:
    """Whether a row's observation counts towards the metrics.

    An absent gold entity is a miss, so it keeps the row. Any other issue
    means that the observation is incomplete.
    """
    return set(issues) <= {absent_issue(item) for item in gold_entities(expected)}


def gold_entities(expected: Label) -> tuple[Resolved, ...]:
    if isinstance(expected, Resolved):
        return (expected,)
    if isinstance(expected, Ambiguous):
        return expected.includes
    if isinstance(expected, ParseExpectation):
        return tuple(
            span.identity for span in expected.spans if span.identity is not None
        )
    if isinstance(expected, SuggestExpectation):
        return expected.relevant
    return ()
