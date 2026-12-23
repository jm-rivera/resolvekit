"""Ask custom matchers about all the cases before matching starts."""

from __future__ import annotations

import math
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from time import perf_counter
from typing import TYPE_CHECKING

from resolvekit.capabilities._compiler import BoundMatcher
from resolvekit.core.api.query.context import coerce_context
from resolvekit.core.api.query.matchers import MatcherCall, _checked
from resolvekit.core.api.query.operation import Operation
from resolvekit.core.parse.engine import _parse_steps
from resolvekit.core.util.lookup_input import coerce_lookup_input
from resolvekit.evals._inputs.collections import ParseCase
from resolvekit.evals._inputs.resolution import Case, CaseId
from resolvekit.evals._results.report import MatcherUse

if TYPE_CHECKING:
    from resolvekit import Resolver
    from resolvekit.capabilities import Match, Matcher
    from resolvekit.core.api.query.mentions import ResolverMentionMatchers
    from resolvekit.core.model.matcher_answers import RowAnswers
    from resolvekit.core.parse.engine import _Questions, _Steps
    from resolvekit.evals._execution.custom import EvaluationCase

type _Reply = tuple[Match, ...] | Exception


class SharedReplies:
    """What each ``Matcher`` object replied, kept for both arms of a comparison."""

    def __init__(self) -> None:
        # Holding the matcher keeps its id() from being reused.
        self._replies: dict[int, tuple[Matcher, dict[str, _Reply]]] = {}

    def of(self, matcher: Matcher) -> dict[str, _Reply]:
        return self._replies.setdefault(id(matcher), (matcher, {}))[1]


@dataclass(slots=True)
class _Meter:
    """Stand in for a matcher's function, to count, time and reuse its calls."""

    matcher: Matcher
    replies: dict[str, _Reply]
    calls: int = 0
    texts: int = 0
    reused: int = 0
    seconds: float = 0.0

    def ask(self, texts: list[str]) -> dict[str, tuple[Match, ...]]:
        new = [text for text in texts if text not in self.replies]
        self.reused += len(texts) - len(new)
        if new:
            self.calls += 1
            self.texts += len(new)
            started = perf_counter()
            try:
                reply = _checked(self.matcher, new, self.matcher.function(list(new)))
                self.replies.update(reply)
            except Exception as error:  # The function is the user's code.
                self.replies.update(dict.fromkeys(new, error))
            finally:
                self.seconds += perf_counter() - started
        found: dict[str, tuple[Match, ...]] = {}
        for text in texts:
            reply = self.replies[text]
            if isinstance(reply, Exception):
                # The resolver reports a failed call for the whole batch.
                raise reply
            found[text] = reply
        return found


@dataclass(frozen=True, slots=True)
class AskedMatchers:
    """What the matchers said about the cases, and how much work it took.

    Attributes:
        call: Every question so far. A parse case repeats its own at no cost.
        answers: The answers for each lookup case.
        used: The matchers that answered or failed for each case.
    """

    call: MatcherCall | None = None
    answers: dict[CaseId, RowAnswers] = field(default_factory=dict)
    used: dict[CaseId, dict[str, None]] = field(default_factory=dict)
    _meters: tuple[_Meter, ...] = ()

    def used_by(self, case: EvaluationCase) -> tuple[str, ...]:
        return tuple(self.used.get(case.id, ()))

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
        names = [answer.matcher for answer in answers.answers]
        if answers.failed is not None:
            names.append(answers.failed)
        self.used.setdefault(case_id, {}).update(dict.fromkeys(names))


def ask_matchers(
    resolver: Resolver, cases: Sequence[EvaluationCase], shared: SharedReplies
) -> AskedMatchers:
    """Ask the resolver's matchers about all lookup and parse cases, in batches."""
    compiled = resolver._compiled
    # A closed resolver raises for each case, whose row then reports it.
    if compiled is None or not compiled.matchers or resolver._closed:
        return AskedMatchers()
    meters = tuple(
        _Meter(bound.matcher, shared.of(bound.matcher)) for bound in compiled.matchers
    )
    metered = [
        BoundMatcher(replace(bound.matcher, function=meter.ask), bound.domains)
        for bound, meter in zip(compiled.matchers, meters, strict=True)
    ]
    call = MatcherCall(
        [bound for bound in metered if bound.matcher.evidence == "exact"],
        [bound for bound in metered if bound.matcher.evidence == "inexact"],
    )
    asked = AskedMatchers(call, _meters=meters)
    with Operation(resolver):
        _ask_about_lookups(resolver, cases, call, asked)
        _ask_about_mentions(resolver, cases, call, asked)
    return asked


def _ask_about_lookups(
    resolver: Resolver,
    cases: Sequence[EvaluationCase],
    call: MatcherCall,
    asked: AskedMatchers,
) -> None:
    rows = {}
    for case in cases:
        if not isinstance(case, Case) or case.from_system is not None:
            continue
        # A case that cannot be prepared raises again in its own lookup.
        with suppress(Exception):
            text = coerce_lookup_input(case.input)
            if text is not None:
                domains = resolver._validate_lookup_options(case._call_domain, None)
                context = coerce_context(case.context, resolver=resolver)
                rows[case.id] = (text, context, domains)
    replies = resolver._ask_matchers(list(rows.values()), call=call)
    for case_id, answers in zip(rows, replies, strict=True):
        if answers is not None:
            asked.answers[case_id] = answers
            asked._mark(case_id, answers)


@dataclass(slots=True)
class _Document:
    """A parse case that is worked on up to its next questions."""

    case_id: CaseId
    matchers: ResolverMentionMatchers
    steps: _Steps[object]
    questions: _Questions | None = None

    def advance(self, answers: list[RowAnswers] | None) -> None:
        self.questions = None
        # StopIteration ends the document. An error raises again when the case
        # itself is parsed.
        with suppress(Exception):
            self.questions = self.steps.send(answers)


def _ask_about_mentions(
    resolver: Resolver,
    cases: Sequence[EvaluationCase],
    call: MatcherCall,
    asked: AskedMatchers,
) -> None:
    """Parse all documents in step, so that their questions share batches.

    Only the replies are kept. Each case is parsed again on its own, which gives
    it its own time budget without the time of the matchers.
    """
    documents = []
    for case in cases:
        if isinstance(case, ParseCase):
            with suppress(Exception):
                document = _document(resolver, case, call)
                document.advance(None)
                documents.append(document)
    for exact in (True, False):
        while turn := [
            (document, questions.texts)
            for document in documents
            if (questions := document.questions) and questions.exact is exact
        ]:
            call.ask(
                [
                    question
                    for document, texts in turn
                    for question in document.matchers.questions(texts)
                ],
                exact=exact,
            )
            for document, texts in turn:
                answers = document.matchers.ask(texts, exact=exact)
                for answer in answers:
                    asked._mark(document.case_id, answer)
                document.advance(answers)


def _document(resolver: Resolver, case: ParseCase, call: MatcherCall) -> _Document:
    """Prepare a case as ``parse_observation`` does, without its time budget."""
    domain = case._call_domain
    resolver._validate_parse_domain(domain)
    context = coerce_context(case.context, resolver=resolver, deadline=math.inf)
    matchers = resolver._mention_matchers(domain, context, None, call)
    text = case.input
    assert matchers is not None
    assert isinstance(text, str)
    steps = _parse_steps(
        text,
        backend=resolver,
        domain=domain,
        context=context,
        confidence_threshold=case.confidence_threshold,
        include_nil=True,
        correct_spelling=False,
        row_idx=None,
        deadline=None,
        failures=None,
        matchers=matchers,
    )
    return _Document(case.id, matchers, steps)
