"""Ask custom matchers about the cases, in batches where no case has a timeout."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Hashable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from itertools import groupby
from time import perf_counter
from typing import TYPE_CHECKING, Any

from resolvekit.capabilities import Fail
from resolvekit.core.api.loading.capabilities import data_identity
from resolvekit.core.api.query.context import _normalize_domain, coerce_context
from resolvekit.core.api.query.matchers import (
    BoundMethod,
    MatcherCall,
    Reply,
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
    from resolvekit.capabilities import Capability, Question
    from resolvekit.core.model.matcher_answers import RowAnswers
    from resolvekit.evals._execution.custom import EvaluationCase

# The replies of a method to each batch that it was sent.
type _Batches = dict[tuple[Hashable, ...], list[Reply]]
# What an answer depends on besides the question: the declared object, the method and
# the data that open() saw.
type _Asked = tuple[int, str, str]


class SharedReplies:
    """What each capability replied, kept for both arms of a comparison.

    A reply serves the other arm only if that has the same object in its selection
    and the same data, and only for the same batch, because a method may answer a
    question differently beside others. A failure leaves nothing here, so the other
    arm asks again.
    """

    def __init__(self) -> None:
        # Holding the capability keeps its id() from being reused.
        self._replies: dict[_Asked, tuple[Capability, _Batches]] = {}

    def of(self, resolver: Resolver, method: BoundMethod) -> _Batches:
        declared = method.declared
        data = json.dumps(data_identity(resolver, declared.domains), sort_keys=True)
        key = (id(declared.capability), method.kind, data)
        return self._replies.setdefault(key, (declared.capability, {}))[1]


@dataclass(slots=True)
class _Meter:
    """Stand in for a method, to count, time and reuse its calls."""

    method: BoundMethod
    batches: _Batches
    calls: int = 0
    texts: int = 0
    reused: int = 0
    seconds: float = 0.0

    def ask(self, questions: Sequence[Question]) -> list[Reply]:
        batch = tuple(map(question_key, questions))
        if (known := self.batches.get(batch)) is not None:
            self.reused += len(batch)
            return known
        reply = self.ask_again(questions)
        if not any(isinstance(answer, Fail) for answer in reply):
            self.batches[batch] = reply
        return reply

    def ask_again(self, questions: Sequence[Question]) -> list[Reply]:
        """Call the method, even for a batch that has a reply."""
        self.calls += 1
        self.texts += len(questions)
        started = perf_counter()
        try:
            return self.method.ask(questions)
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
            _use(name, list(meters))
            for name, meters in groupby(self._meters, key=lambda m: m.method.name)
        )

    def _mark(self, case_id: CaseId, answers: RowAnswers) -> None:
        names = [reply.matcher for reply in (*answers.answers, *answers.rejections)]
        if answers.failed is not None:
            names.append(answers.failed)
        self.used.setdefault(case_id, {}).update(dict.fromkeys(names))


def _use(name: str, meters: list[_Meter]) -> MatcherUse:
    return MatcherUse(
        name=name,
        calls=sum(meter.calls for meter in meters),
        texts=sum(meter.texts for meter in meters),
        reused=sum(meter.reused for meter in meters),
        seconds=sum(meter.seconds for meter in meters),
    )


def ask_matchers(
    resolver: Resolver, cases: Sequence[EvaluationCase], shared: SharedReplies
) -> AskedMatchers:
    """Ask the matchers about all lookup and parse cases without a timeout."""
    # A closed resolver raises for each case, whose row then reports it.
    step = resolver._resolve_flow.matchers
    if step is None or resolver._closed:
        return AskedMatchers()
    methods = step.methods
    meters = tuple(_Meter(method, shared.of(resolver, method)) for method in methods)

    def start(
        asks: Sequence[Callable[[Sequence[Question]], list[Reply]]],
    ) -> MatcherCall:
        return MatcherCall(
            [
                replace(method, ask=ask)
                for method, ask in zip(methods, asks, strict=True)
            ]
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
                    case.min_score,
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
