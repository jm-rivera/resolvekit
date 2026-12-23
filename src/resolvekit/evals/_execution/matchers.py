"""Ask custom matchers about all the lookup cases before matching starts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from time import perf_counter
from typing import TYPE_CHECKING

from resolvekit.capabilities._compiler import BoundMatcher
from resolvekit.core.api.query.context import coerce_context
from resolvekit.core.api.query.matchers import _checked
from resolvekit.core.api.query.operation import Operation
from resolvekit.core.engine import MultiPackRunner
from resolvekit.core.util.lookup_input import coerce_lookup_input
from resolvekit.evals._inputs.resolution import Case, CaseId
from resolvekit.evals._results.report import MatcherUse

if TYPE_CHECKING:
    from resolvekit import Resolver
    from resolvekit.capabilities import Match, Matcher
    from resolvekit.core.api.query.matchers import Row
    from resolvekit.core.model.matcher_answers import RowAnswers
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
    """The answers for each lookup case, and how much work they took."""

    answers: Mapping[CaseId, RowAnswers | Exception] = field(default_factory=dict)
    uses: tuple[MatcherUse, ...] = ()

    def answers_for(self, case: Case) -> RowAnswers | None:
        """Return the answers for a case, or None if it is not sent to matchers."""
        answers = self.answers.get(case.id)
        if isinstance(answers, Exception):
            raise answers
        return answers


def ask_matchers(
    resolver: Resolver, cases: Sequence[EvaluationCase], shared: SharedReplies
) -> AskedMatchers:
    """Ask the resolver's matchers about all lookup cases, in batches."""
    compiled = resolver._compiled
    if compiled is None or not compiled.matchers:
        return AskedMatchers()
    meters = [
        _Meter(bound.matcher, shared.of(bound.matcher)) for bound in compiled.matchers
    ]
    runner = resolver._runner
    assert isinstance(runner, MultiPackRunner)
    step = resolver._matcher_step(
        [
            BoundMatcher(replace(bound.matcher, function=meter.ask), bound.domains)
            for bound, meter in zip(compiled.matchers, meters, strict=True)
        ],
        runner,
    )
    rows: dict[CaseId, Row] = {}
    for case in cases:
        if isinstance(case, Case) and (row := _row(resolver, case)) is not None:
            rows[case.id] = row
    answers: dict[CaseId, RowAnswers | Exception]
    try:
        with Operation(resolver):
            answers = dict(zip(rows, step.ask(list(rows.values())), strict=True))
    except Exception as error:
        # A failing store. Each case reports it, and none asks on its own.
        answers = dict.fromkeys(rows, error)
    return AskedMatchers(
        answers,
        tuple(
            MatcherUse(
                name=meter.matcher.name,
                calls=meter.calls,
                texts=meter.texts,
                reused=meter.reused,
                seconds=meter.seconds,
            )
            for meter in meters
        ),
    )


def used_matchers(answers: RowAnswers | None) -> tuple[str, ...]:
    """Name the matchers that answered or failed for a row, without repeats."""
    if answers is None:
        return ()
    names = [answer.matcher for answer in answers.answers]
    if answers.failed is not None:
        names.append(answers.failed)
    return tuple(dict.fromkeys(names))


def _row(resolver: Resolver, case: Case) -> Row | None:
    """Prepare a case as ``resolve()`` does, or return None if it asks no matcher."""
    if case.from_system is not None:
        return None
    try:
        text = coerce_lookup_input(case.input)
        if text is None or not text.strip() or resolver._sentinel_result(text):
            return None
        domains = resolver._validate_lookup_options(case._call_domain, None)
        context = coerce_context(case.context, resolver=resolver)
        return resolver._query_preparer.prepare_query(text, context, domains)
    except Exception:
        # The lookup of this case raises the same error, and its row reports it.
        return None
