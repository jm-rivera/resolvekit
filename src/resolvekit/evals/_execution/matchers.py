"""Ask custom matchers about the cases, in batches where no case has a timeout."""

from __future__ import annotations

import math
from collections.abc import Callable, Hashable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from time import perf_counter
from typing import TYPE_CHECKING, Any

from resolvekit.capabilities._compiler import BoundMatcher
from resolvekit.core.api.query.context import _normalize_domain, coerce_context
from resolvekit.core.api.query.matchers import (
    MatcherCall,
    Reply,
    _checked,
    question_key,
)
from resolvekit.core.api.query.mentions import ResolverMentionMatchers
from resolvekit.core.api.query.operation import Operation
from resolvekit.core.model import ReasonCode, ResolutionResult, ResolutionStatus
from resolvekit.core.parse.engine import (
    ParseCall,
    ParseScope,
    detect,
    link_documents,
    target_packs,
)
from resolvekit.core.util.lookup_input import coerce_lookup_input
from resolvekit.evals._inputs.collections import ParseCase
from resolvekit.evals._inputs.resolution import Case, CaseId
from resolvekit.evals._results.report import MatcherUse

if TYPE_CHECKING:
    from resolvekit import Resolver
    from resolvekit.capabilities import Matcher, Question
    from resolvekit.capabilities._declarations import Ask
    from resolvekit.core.model.matcher_answers import RowAnswers
    from resolvekit.evals._execution.custom import EvaluationCase

# The replies of a function to each batch that it was sent.
type _Batches = dict[tuple[Hashable, ...], list[Reply]]


class SharedReplies:
    """What each ``Matcher`` object replied, kept for both arms of a comparison.

    A reply serves the other arm only for the same batch, because a function may
    answer a question differently beside others. A failed call leaves nothing
    here, so the other arm asks again.
    """

    def __init__(self) -> None:
        # Holding the matcher keeps its id() from being reused.
        self._replies: dict[int, tuple[Matcher | Ask, _Batches]] = {}

    def of(self, matcher: Matcher | Ask) -> _Batches:
        return self._replies.setdefault(id(matcher), (matcher, {}))[1]


@dataclass(slots=True)
class _Meter:
    """Stand in for a matcher's function, to count, time and reuse its calls."""

    matcher: Matcher | Ask
    batches: _Batches
    calls: int = 0
    texts: int = 0
    reused: int = 0
    seconds: float = 0.0

    def ask(self, questions: list[Question]) -> list[Reply]:
        batch = tuple(map(question_key, questions))
        if (known := self.batches.get(batch)) is not None:
            self.reused += len(batch)
            return known
        self.batches[batch] = reply = self.ask_again(questions)
        return reply

    def ask_again(self, questions: list[Question]) -> list[Reply]:
        """Call the function, even for a batch that has a reply."""
        self.calls += 1
        self.texts += len(questions)
        started = perf_counter()
        try:
            reply = self.matcher.function(list(questions))
            return _checked(self.matcher, len(questions), reply)
        finally:
            self.seconds += perf_counter() - started


@dataclass(frozen=True, slots=True)
class AskedMatchers:
    """What the matchers said about the cases, and how much work it took.

    Attributes:
        shared: The questions of all cases without a timeout. Such a case repeats
            its own without calling the functions again.
        timed: The questions of each case with a timeout. It asks them as the
            public call does, so its budget covers the same work.
        unreadable: The answers of lookup cases whose stored data could not be read.
        used: The matchers that answered or failed for each case.
    """

    shared: MatcherCall | None = None
    timed: dict[CaseId, MatcherCall] = field(default_factory=dict)
    unreadable: dict[CaseId, RowAnswers] = field(default_factory=dict)
    used: dict[CaseId, dict[str, None]] = field(default_factory=dict)
    _meters: tuple[_Meter, ...] = ()

    def used_by(self, case: EvaluationCase) -> tuple[str, ...]:
        if (timed := self.timed.get(case.id)) is not None:
            return timed.answered_by
        return tuple(self.used.get(case.id, ()))

    def call(self, case: EvaluationCase) -> MatcherCall | None:
        """Return the questions that *case* starts from."""
        return self.timed.get(case.id, self.shared)

    def uses(self) -> tuple[MatcherUse, ...]:
        return tuple(
            MatcherUse(
                name=meter.matcher.name,
                calls=meter.calls,
                texts=meter.texts,
                reused=meter.reused,
                seconds=meter.seconds,
            )
            for meter in self._meters
        )

    def _mark(self, case_id: CaseId, answers: RowAnswers) -> None:
        names = [reply.matcher for reply in (*answers.answers, *answers.rejections)]
        if answers.failed is not None:
            names.append(answers.failed)
        self.used.setdefault(case_id, {}).update(dict.fromkeys(names))


def ask_matchers(
    resolver: Resolver, cases: Sequence[EvaluationCase], shared: SharedReplies
) -> AskedMatchers:
    """Ask the matchers about all lookup and parse cases without a timeout."""
    compiled = resolver._compiled
    # A closed resolver raises for each case, whose row then reports it.
    if compiled is None or not compiled.matchers or resolver._closed:
        return AskedMatchers()
    meters = tuple(
        _Meter(bound.matcher, shared.of(bound.matcher)) for bound in compiled.matchers
    )

    def start(
        functions: Sequence[Callable[[list[Question]], list[Reply]]],
    ) -> MatcherCall:
        metered = [
            BoundMatcher(replace(bound.matcher, function=function), bound.domains)
            for bound, function in zip(compiled.matchers, functions, strict=True)
        ]
        return MatcherCall(
            [bound for bound in metered if bound.matcher.evidence == "exact"],
            [bound for bound in metered if bound.matcher.evidence == "inexact"],
            [bound for bound in metered if bound.matcher.evidence == "rerank"],
        )

    call = start([meter.ask for meter in meters])
    timed = {
        case.id: start([meter.ask_again for meter in meters])
        for case in cases
        if case.timeout is not None
    }
    asked = AskedMatchers(call, timed, _meters=meters)
    untimed = [case for case in cases if case.id not in timed]
    with Operation(resolver):
        _ask_about_lookups(resolver, untimed, call, asked)
        _ask_about_mentions(resolver, untimed, call, asked)
    return asked


def _ask_about_lookups(
    resolver: Resolver,
    cases: Sequence[EvaluationCase],
    call: MatcherCall,
    asked: AskedMatchers,
) -> None:
    # A case with min_tier accepts no suggestion, so it asks no inexact matcher.
    rows: dict[bool, dict] = {True: {}, False: {}}
    for case in cases:
        if not isinstance(case, Case) or case.from_system is not None:
            continue
        # A case that cannot be prepared raises again in its own lookup.
        with suppress(Exception):
            text = coerce_lookup_input(case.input)
            if text is not None:
                domains = resolver._validate_lookup_options(case._call_domain, None)
                context = coerce_context(
                    case.context, resolver=resolver, domains=domains
                )
                rows[case.min_tier is None][case.id] = (text, context, domains)
    for suggestions, chosen in rows.items():
        replies = resolver._ask_matchers(
            list(chosen.values()), suggestions=suggestions, call=call
        )
        for case_id, answers in zip(chosen, replies, strict=True):
            if answers is not None:
                if answers.unreadable:
                    asked.unreadable[case_id] = answers
                asked._mark(case_id, answers)


def _ask_about_mentions(
    resolver: Resolver,
    cases: Sequence[EvaluationCase],
    call: MatcherCall,
    asked: AskedMatchers,
) -> None:
    """Link the mentions of all parse cases, so that their questions share batches.

    Only the replies are kept. Each case is parsed again on its own.
    """
    matchers = _CaseMatchers(resolver, call, deadline=None)
    parse_call = ParseCall(backend=resolver, matchers=matchers)
    documents = {}
    for case in cases:
        # A case that cannot be read raises again when it is parsed.
        with suppress(Exception):
            if isinstance(case, ParseCase):
                text, domain = case.input, case._call_domain
                assert isinstance(text, str)
                resolver._validate_parse_domain(domain)
                scope = ParseScope(
                    target_packs(domain, resolver),
                    coerce_context(
                        case.context,
                        resolver=resolver,
                        domains=_normalize_domain(domain),
                        deadline=math.inf,
                    ),
                    case.confidence_threshold,
                )
                documents[case.id] = detect(text, scope, parse_call)
    link_documents(list(documents.values()), parse_call)
    for case_id, document in documents.items():
        for mention in document.mentions:
            if mention.answers is not None:
                asked._mark(case_id, mention.answers)


class _CaseMatchers(ResolverMentionMatchers):
    """The matchers of all parse cases, where one faulty answer stops no other case."""

    def combine(self, text: str, **match: Any) -> ResolutionResult:
        try:
            return super().combine(text, **match)
        except Exception:  # The case raises it again when it is parsed.
            return ResolutionResult(
                status=ResolutionStatus.ERROR, reasons=(ReasonCode.INTERNAL_ERROR,)
            )
