"""Ask custom capabilities about the cases, in batches where no case has a timeout."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Hashable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from itertools import groupby
from time import perf_counter
from typing import TYPE_CHECKING, Any

from resolvekit._core.api.loading.capabilities import data_identity
from resolvekit._core.api.query.capabilities import (
    BoundMethod,
    CapabilityCall,
    CapabilityStep,
    Reply,
)
from resolvekit._core.api.query.context import coerce_context
from resolvekit._core.api.query.match_policy import MatchPolicy, match_policy_options
from resolvekit._core.api.query.mentions import ResolverMentionCapabilities
from resolvekit._core.api.query.operation import Operation
from resolvekit._core.model import ReasonCode, ResolutionResult, ResolutionStatus
from resolvekit._core.parse.engine import (
    ParseCall,
    ParseScope,
    detect,
    link_documents,
    target_packs,
)
from resolvekit._core.util.lookup_input import coerce_lookup_input
from resolvekit.capabilities import Fail
from resolvekit.evals._inputs.collections import ParseCase
from resolvekit.evals._inputs.resolution import Case, CaseId
from resolvekit.evals._results.report import CapabilityUse

if TYPE_CHECKING:
    from resolvekit import Resolver
    from resolvekit._core.model.capability_answers import RowAnswers
    from resolvekit.capabilities import Capability, Question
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
        batch = tuple(question._key() for question in questions)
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
class AskedCapabilities:
    """What the capabilities said about the cases, and how much work it took.

    Attributes:
        shared: The questions of all cases without a timeout. Such a case repeats
            its own without calling the methods again.
        timed: The questions of each case with a timeout. It asks them as the
            public call does, so its budget covers the same work.
        unreadable: The answers of lookup cases whose stored data could not be read.
        used: The capabilities that answered or failed for each case.
    """

    shared: CapabilityCall | None = None
    timed: dict[CaseId, CapabilityCall] = field(default_factory=dict)
    unreadable: dict[CaseId, RowAnswers] = field(default_factory=dict)
    used: dict[CaseId, dict[str, None]] = field(default_factory=dict)
    _meters: tuple[_Meter, ...] = ()

    def used_by(self, case: EvaluationCase) -> tuple[str, ...]:
        if (timed := self.timed.get(case.id)) is not None:
            return timed.answered_by
        return tuple(self.used.get(case.id, ()))

    def call(self, case: EvaluationCase) -> CapabilityCall | None:
        """Return the questions that *case* starts from."""
        return self.timed.get(case.id, self.shared)

    def uses(self) -> tuple[CapabilityUse, ...]:
        return tuple(
            _use(name, list(meters))
            for name, meters in groupby(self._meters, key=lambda m: m.method.name)
        )

    def _mark(self, case_id: CaseId, answers: RowAnswers) -> None:
        names = [reply.capability for reply in (*answers.answers, *answers.rejections)]
        if answers.reranking is not None:
            names += answers.reranking.answered_by
        for failure in (answers, answers.set_aside):
            if failure is not None and failure.failed is not None:
                names.append(failure.failed)
        self.used.setdefault(case_id, {}).update(dict.fromkeys(names))


def _use(name: str, meters: list[_Meter]) -> CapabilityUse:
    return CapabilityUse(
        name=name,
        calls=sum(meter.calls for meter in meters),
        texts=sum(meter.texts for meter in meters),
        reused=sum(meter.reused for meter in meters),
        seconds=sum(meter.seconds for meter in meters),
    )


def ask_capabilities(
    resolver: Resolver, cases: Sequence[EvaluationCase], shared: SharedReplies
) -> AskedCapabilities:
    """Ask the capabilities about all lookup and parse cases without a timeout."""
    # A closed resolver raises for each case, whose row then reports it.
    step = resolver._resolve_flow.capabilities
    if step is None or resolver._closed:
        return AskedCapabilities()
    methods = step.methods
    meters = tuple(_Meter(method, shared.of(resolver, method)) for method in methods)

    def start(
        asks: Sequence[Callable[[Sequence[Question]], list[Reply]]],
    ) -> CapabilityCall:
        return CapabilityCall(
            [
                replace(method, ask=ask)
                for method, ask in zip(methods, asks, strict=True)
            ],
            is_blocked=resolver._resolve_flow.names_nothing,
            check_system=resolver._code_lookup.validate_system,
        )

    call = start([meter.ask for meter in meters])
    timed = {
        case.id: start([meter.ask_again for meter in meters])
        for case in cases
        if case.timeout is not None
    }
    asked = AskedCapabilities(call, timed, _meters=meters)
    untimed = [case for case in cases if case.id not in timed]
    with Operation(resolver):
        _ask_about_lookups(resolver, step, untimed, call, asked)
        _ask_about_mentions(resolver, untimed, call, asked)
    return asked


def _ask_about_lookups(
    resolver: Resolver,
    step: CapabilityStep,
    cases: Sequence[EvaluationCase],
    call: CapabilityCall,
    asked: AskedCapabilities,
) -> None:
    # The rules of a case say which methods it asks.
    rows: dict[tuple[MatchPolicy | None, str | None], dict] = {}
    for case in cases:
        if not isinstance(case, Case):
            continue
        # A case that cannot be prepared raises again in its own lookup.
        with suppress(Exception):
            text = coerce_lookup_input(case.input)
            if text is not None:
                domains = resolver._resolve_flow.check_options(
                    case._call_domain, case.from_system
                )
                context = coerce_context(
                    case.context, resolver=resolver, domains=domains
                )
                rules = match_policy_options(
                    case.min_tier,
                    case.prefer_types,
                    default=resolver._preferred_types,
                )
                chosen = rows.setdefault((rules.get("policy"), case.from_system), {})
                chosen[case.id] = (text, context, domains)
    for (policy, from_system), chosen in rows.items():
        replies = step.ask_ahead(
            list(chosen.values()),
            from_system=from_system,
            policy=policy,
            call=call,
        )
        for case_id, answers in zip(chosen, replies, strict=True):
            if answers is not None:
                if answers.unreadable:
                    asked.unreadable[case_id] = answers
                asked._mark(case_id, answers)


def _ask_about_mentions(
    resolver: Resolver,
    cases: Sequence[EvaluationCase],
    call: CapabilityCall,
    asked: AskedCapabilities,
) -> None:
    """Link the mentions of all parse cases, so that their questions share batches.

    Only the replies are kept. Each case is parsed again on its own.
    """
    capabilities = _CaseCapabilities(resolver, call, deadline=None)
    parse_call = ParseCall(backend=resolver, capabilities=capabilities)
    documents = {}
    for case in cases:
        # A case that cannot be read raises again when it is parsed.
        with suppress(Exception):
            if isinstance(case, ParseCase):
                text, domain = case.input, case._call_domain
                assert isinstance(text, str)
                domains = resolver._resolve_flow.check_options(domain, None)
                scope = ParseScope(
                    target_packs(domain, resolver),
                    coerce_context(
                        case.context,
                        resolver=resolver,
                        domains=domains,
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


class _CaseCapabilities(ResolverMentionCapabilities):
    """The capabilities of all parse cases, where one faulty answer stops no other case."""

    def combine(self, text: str, **match: Any) -> ResolutionResult:
        try:
            return super().combine(text, **match)
        except Exception:  # The case raises it again when it is parsed.
            return ResolutionResult(
                status=ResolutionStatus.ERROR, reasons=(ReasonCode.INTERNAL_ERROR,)
            )
