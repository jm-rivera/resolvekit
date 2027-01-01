"""Ask the custom capabilities, and look their answers up in the loaded data.

The engine never calls a user's method. ``ask`` runs before matching and takes
any number of rows. ``settle`` then combines the answers of one row with its
built-in result. ``rerank`` runs last, on the candidates of the settled rows.
"""

from __future__ import annotations

import logging
import math
import time
from collections import defaultdict
from collections.abc import (
    Callable,
    Hashable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
    Set,
)
from contextlib import suppress
from dataclasses import dataclass, replace
from functools import cached_property, partial
from itertools import batched, islice
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast

from resolvekit._core.api.query.match_policy import MatchPolicy
from resolvekit._core.api.query.rerank import Ranking, match_levels
from resolvekit._core.engine.interfaces import PipelineResult
from resolvekit._core.engine.settle import (
    CapabilityEvidence,
    CapabilityHit,
    GetEntity,
    StoredText,
    is_open,
    list_guesses,
    owner_summary,
    settle,
)
from resolvekit._core.engine.tier_utils import EXACT_TIERS, build_candidate_summary
from resolvekit._core.errors import UnknownCodeSystemError
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.explain.events import EventType, TraceEvent
from resolvekit._core.explain.helpers import (
    emit_constraint_applied,
    emit_pipeline_error,
    filter_rules,
    trace_enabled,
)
from resolvekit._core.explain.sink import MemoryTraceSink, NullTraceSink
from resolvekit._core.linking.exact_code import check_deadline
from resolvekit._core.model import (
    Candidate as FoundCandidate,
)
from resolvekit._core.model import (
    CandidateSummary,
    EntityRecord,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.capability_answers import (
    Answer,
    Rejection,
    RowAnswers,
    cause_of,
)
from resolvekit._core.model.result import Cause
from resolvekit._core.util.normalization import NormalizationError
from resolvekit.capabilities import Candidate, Fail, Match, Question, Reject
from resolvekit.capabilities._declarations import (
    NoOpinion,
    Raised,
    signature_fault,
)

if TYPE_CHECKING:
    from resolvekit._core.api.query.codes import CodeLookup
    from resolvekit._core.api.query.prepare import QueryPreparer
    from resolvekit._core.engine import MultiPackRunner
    from resolvekit._core.explain import TraceSink
    from resolvekit.capabilities._compiler import BoundCapability

logger = logging.getLogger(__name__)

_INVALID = "Capability %r gave an invalid answer: %s"

_CAPABILITY_REASONS = (
    (ReasonCode.CAPABILITY_MATCH,),
    (ReasonCode.CAPABILITY_SUGGESTION,),
)

# The decisions that an answer without a known entity leads to.
_NAMES_UNKNOWN = frozenset(
    {ReasonCode.CAPABILITY_UNKNOWN_ENTITY, ReasonCode.CAPABILITY_CONFLICT}
)

_UNSEARCHED = ResolutionResult(
    status=ResolutionStatus.NO_MATCH, reasons=(ReasonCode.NO_CANDIDATES,)
)

# A prepared text with its row filters. The text is the query's ``raw_text``, and
# the filters are the query's domains and the context.
type Row = tuple[Query, ResolutionContext]

type MethodName = Literal["match", "search", "rerank"]

# What match() or search() said about one question. An empty tuple is no opinion.
type Answered = tuple[Match | Candidate, ...] | Reject | Fail | NoOpinion

# What rerank() said: a score for each candidate, or None in place of one that it
# takes out.
type Judged = tuple[float | None, ...] | Match | Reject | Fail

type Reply = Answered | Judged

# A question about a row, with the answers that it has so far.
type _Asked = tuple[Question, RowAnswers]

# Matches one row in some domains, or in all of them for None.
type BuiltIn = Callable[[frozenset[str] | None, TraceSink | None], PipelineResult]


@dataclass(frozen=True, slots=True)
class BoundMethod:
    """One method of an open capability.

    Attributes:
        declared: The capability in the selection, whose attributes apply.
        kind: Which method it is.
        ask: Returns a reply for each question, in order. It raises when the
            author's code failed as a whole.
        is_closed: Tells whether the resolver that asks has been closed.
        logged: The classes of error whose traceback is in the log already.
    """

    declared: BoundCapability
    kind: MethodName
    ask: Callable[[Sequence[Question]], list[Reply]]
    is_closed: Callable[[], bool]
    logged: set[type[Exception]]

    @property
    def name(self) -> str:
        return self.declared.label

    @property
    def overrides(self) -> bool:
        """Whether its answers win over stored names and other capabilities."""
        return self.kind == "match" and self.declared.capability.overrides_stored


def read_replies(
    name: str,
    kind: MethodName,
    method: Callable[[Sequence[Question]], Mapping[Question, object]],
    is_closed: Callable[[], bool],
    logged: set[type[Exception]],
    questions: Sequence[Question],
) -> list[Reply]:
    """Call the ``_bulk`` form of a method, and check what it returns.

    An invalid answer fails its own question, and a method that takes or returns the
    wrong thing fails them all. The log says why, without the texts.

    Raises:
        ResolverClosedError: If the resolver was closed while the method read its
            catalogue.
    """
    replies: list[Reply]
    try:
        answered = method(questions)
    except TypeError:
        if (fault := signature_fault(f"{kind}_bulk", method)) is None:
            raise
        replies = [_Invalid(fault)] * len(questions)
    else:
        if fault := _mapping_fault(kind, answered, questions):
            replies = [_Invalid(fault)] * len(questions)
        else:
            replies = [
                _checked_scores(q, answered.get(q))
                if kind == "rerank"
                else _checked(kind, answered.get(q))
                for q in questions
            ]
    if raised := [reply for reply in replies if isinstance(reply, Raised)]:
        for reply in raised:
            if isinstance(reply.error, ResolverClosedError) and is_closed():
                raise reply.error
        share = f" on {len(raised)} of {len(questions)} texts"
        _log_failure(name, share, raised[0].error, logged)
    for fault in sorted({r.reason for r in replies if isinstance(r, _Invalid)}):
        logger.warning(_INVALID, name, fault)
    return replies


class _Invalid(Fail):
    """An answer that the author did not mean as a failure."""


def _mapping_fault(
    kind: MethodName, answered: object, questions: Sequence[Question]
) -> str | None:
    """Say why the reply of a ``_bulk`` method cannot be read, or return None."""
    if not isinstance(answered, Mapping):
        return (
            f"{kind}_bulk() must return a dictionary from questions to answers, "
            f"got {type(answered).__name__}"
        )
    if strangers := answered.keys() - set(questions):
        return (
            f"{len(strangers)} keys of the reply of {kind}_bulk() are not questions; "
            "use the questions that it received"
        )
    return None


def _checked(kind: MethodName, answer: object) -> Answered:  # noqa: PLR0911 - one return for each kind of answer
    """Return the engine's form of one answer."""
    if answer is None:
        return ()
    if isinstance(answer, NoOpinion):
        return answer
    if isinstance(answer, Fail) or (isinstance(answer, Reject) and kind != "search"):
        return answer
    if kind == "match":
        if isinstance(answer, Match):
            return (answer,)
        return _invalid(kind, answer, "a Match, a Reject, a Fail or None")
    if not isinstance(answer, (list, tuple)):
        return _invalid(kind, answer, "a list of Candidate objects, a Fail or None")
    candidates = tuple(item for item in answer if isinstance(item, Candidate))
    if len(candidates) != len(answer):
        others = next(item for item in answer if not isinstance(item, Candidate))
        return _invalid(kind, others, "Candidate objects, in its list")
    return candidates


def _checked_scores(question: Question, answer: object) -> Judged:  # noqa: PLR0911 - one return for each kind of answer
    """Return the engine's form of one answer of rerank()."""
    if answer is None:
        return ()
    if isinstance(answer, (Fail, Reject)):
        return answer
    if isinstance(answer, Match):
        if any(c.entity_id == answer.id for c in question.candidates):
            return answer
        given = " and ".join(filter(None, (answer.id, answer.name)))
        return _Invalid(
            f"rerank() returned a Match for {given or answer.code!r}; "
            "set id to the entity_id of one of question.candidates"
        )
    expected = (
        "a score for each candidate, a Match with the ID of a candidate, "
        "a Reject, a Fail or None"
    )
    if isinstance(answer, (str, bytes, Set, Mapping)) or not isinstance(
        answer, Iterable
    ):
        return _invalid("rerank", answer, expected)
    scores: list[float | None] = []
    # One more than fits shows that there are too many, also in an endless iterator.
    for item in islice(answer, len(question.candidates) + 1):
        if isinstance(item, (str, bytes)):  # float() would read a number in it.
            return _invalid("rerank", item, "numbers or None, in its list")
        try:
            score = None if item is None else float(cast(float, item))
        except (TypeError, ValueError, OverflowError):
            return _invalid("rerank", item, "numbers or None, in its list")
        if score is not None and math.isnan(score):
            return _Invalid(
                "rerank() returned NaN; return None to take a candidate out"
            )
        scores.append(score)
    if len(scores) != len(question.candidates):
        given = "more" if len(scores) > len(question.candidates) else str(len(scores))
        return _Invalid(
            f"rerank() returned {given} scores for "
            f"{len(question.candidates)} candidates; return one for each, in order"
        )
    return tuple(scores)


def _invalid(kind: MethodName, answer: object, expected: str) -> _Invalid:
    given = type(answer).__name__
    if isinstance(answer, type):
        given = f"the class {answer.__name__}"
    return _Invalid(f"{kind}() returned {given}; return {expected}")


def _log_failure(
    name: str, share: str, error: Exception, logged: set[type[Exception]]
) -> None:
    """Log the traceback of a class of error once, and then only its name.

    ``suggest()`` asks a service that is down again at each letter that a user types.
    """
    is_new = type(error) not in logged
    logged.add(type(error))
    logger.warning(
        "Capability %r failed%s: %s",
        name,
        share,
        type(error).__name__,
        exc_info=_explained(error) if is_new else None,
    )


def _explained(error: Exception) -> Exception:
    if isinstance(error, AttributeError) and isinstance(error.obj, Question):
        error.add_note(
            "The method receives a Question. Read the text from question.text."
        )
    return error


def _call(method: BoundMethod, questions: list[Question]) -> list[Reply]:
    """Ask once. If the call raises, log why and fail every question.

    Raises:
        ResolverClosedError: If the resolver that asks was closed. A closed resolver
            that the method uses for itself is a failure like any other.
    """
    questions = [
        replace(q, context=q.context._with_scopes(None), _scopes=q.context._scopes)
        for q in questions
    ]
    try:
        return method.ask(questions)
    except Exception as error:  # The method is the user's code, so any is possible.
        if isinstance(error, ResolverClosedError) and method.is_closed():
            raise
        _log_failure(method.name, "", error, method.logged)
        batch = "" if len(questions) == 1 else f" in a batch of {len(questions)}"
        return [Raised(f"{type(error).__name__}{batch}", error)] * len(questions)


class CapabilityCall:
    """The questions that one public call sends to the capabilities.

    Each method sees a question once, however many rows or documents raise it and
    however often ``ask`` is called. A failed question is not sent again either.

    Args:
        methods: What to ask.
        is_blocked: Whether a text is blocklisted and names no record of the caller. As
            for a code given with its system, only the overriding methods are asked
            about it.
        check_system: Raises for a code system that no loaded domain has.
    """

    def __init__(
        self,
        methods: Sequence[BoundMethod],
        *,
        is_blocked: Callable[[str], bool],
        check_system: Callable[[str], None],
    ) -> None:
        # An overriding answer leaves nothing to ask the others.
        self._methods = sorted(methods, key=lambda method: not method.overrides)
        self._is_blocked = is_blocked
        self._check_system = check_system
        self._replies: dict[tuple[str, str], dict[Hashable, Reply]] = {}
        # Says which method the call waited for when its time ran out, if it was one.
        self.ran_late: str | None = None

    @property
    def answered_by(self) -> tuple[str, ...]:
        """The capabilities that gave an answer or failed, in the order of asking."""
        return tuple(
            name
            for (name, _), replies in self._replies.items()
            if any(reply for reply in replies.values())
        )

    @property
    def overrides(self) -> bool:
        """Whether an answer can win over stored names, the blocklist and codes."""
        return any(method.overrides for method in self._methods)

    def asks_only_overriding(self, question: Question) -> bool:
        """Whether something other than matching decides the text."""
        return question.from_system is not None or self._is_blocked(question.text)

    def ask(
        self,
        questions: Sequence[Question],
        *,
        exact: bool,
        deadline: float | None = None,
        is_blocked: Callable[[str], bool] | None = None,
    ) -> Iterator[RowAnswers]:
        """Ask match() or search(), and yield the answers in order.

        A batch is sent when the caller needs an answer from it, so the answers
        that arrive before *deadline* can be used before it.

        Args:
            questions: Each text with its context and the domains it may match. A
                capability receives those of the domains in which its answers count,
                and is not asked if there are none.
            exact: Whether to ask match(). If not, search() is asked.
            deadline: Checked before each call. A running method is not stopped.
            is_blocked: Replaces the function of the call, for mentions in a text.

        Raises:
            TimeoutError: If a call has to start after *deadline*.
        """
        asked = self._ask(
            "match" if exact else "search",
            questions,
            deadline,
            is_blocked or self._is_blocked,
        )
        for answers in asked:
            yield replace(answers, exact=exact and answers.answered)

    def _ask(
        self,
        kind: MethodName,
        questions: Sequence[Question],
        deadline: float | None,
        is_blocked: Callable[[str], bool],
    ) -> Iterator[RowAnswers]:
        asked: Iterator[_Asked] = ((question, RowAnswers()) for question in questions)
        for method in self._methods:
            if method.kind == kind:
                asked = self._add_answers(method, asked, deadline, is_blocked)
        for _, answers in asked:
            yield answers

    def rerank(
        self, rankings: Sequence[Ranking], *, deadline: float | None = None
    ) -> None:
        """Ask each reranker in turn, and apply its replies to *rankings*.

        Raises:
            TimeoutError: If a call has to start after *deadline*.
        """
        for method in self._methods:
            if method.kind != "rerank":
                continue
            capability = method.declared.capability
            replies = self._replies.setdefault((method.name, method.kind), {})
            asked = [
                (ranking, question, question._key())
                for ranking in rankings
                if ranking.failed is None
                and (
                    question := ranking.question_for(
                        method.declared.domains, capability.candidate_limit
                    )
                )
            ]
            new = {key: question for _, question, key in asked if key not in replies}
            for batch in batched(new.items(), capability.batch_size):
                check_deadline(deadline)
                keys, questions = zip(*batch, strict=True)
                replies.update(
                    zip(
                        keys,
                        self._call(method, list(questions), deadline),
                        strict=True,
                    )
                )
            for ranking, question, key in asked:
                ranking.apply(method.name, question, cast(Judged, replies[key]))

    def _call(
        self, method: BoundMethod, questions: list[Question], deadline: float | None
    ) -> list[Reply]:
        """Ask once, and fail each answer whose code system no loaded domain has."""
        started = time.monotonic()
        replies = _call(method, questions)
        ended = time.monotonic()
        if deadline is not None and ended >= deadline:
            self.ran_late = (
                f"The time ran out while {method.kind}() of the capability "
                f"{method.name!r} was running, which took {ended - started:.1f} s."
            )
            logger.warning("%s", self.ran_late)
        faults: dict[str, _Invalid] = {}
        for system in sorted({s for reply in replies for s in _code_systems(reply)}):
            try:
                self._check_system(system)
            except UnknownCodeSystemError as error:
                fault = f"an answer names a code system of no loaded domain: {error}"
                if error.hint:
                    fault += f"; {error.hint}"
                logger.warning(_INVALID, method.name, fault)
                faults[system] = _Invalid(fault)
        return [
            next((faults[s] for s in _code_systems(reply) if s in faults), reply)
            for reply in replies
        ]

    def _add_answers(
        self,
        method: BoundMethod,
        questions: Iterator[_Asked],
        deadline: float | None,
        is_blocked: Callable[[str], bool],
    ) -> Iterator[_Asked]:
        """Add the answers of one method to the questions, a batch at a time."""
        replies = self._replies.setdefault((method.name, method.kind), {})
        # A row has no key when the method is not asked about it.
        waiting: list[tuple[_Asked, Hashable | None]] = []
        batch: dict[Hashable, Question] = {}

        def answered() -> Iterator[_Asked]:
            if batch:
                check_deadline(deadline)
                reply = self._call(method, list(batch.values()), deadline)
                replies.update(zip(batch, reply, strict=True))
                batch.clear()
            for (question, known), key in waiting:
                if key is None:
                    yield question, known
                else:
                    reply = cast(Answered, replies[key])
                    asked = question.domains & method.declared.domains
                    if isinstance(reply, Fail) and question.context._is_guest(*asked):
                        # Another domain, which the call names, can have the answer.
                        failure = _with_reply(RowAnswers(), method, reply)
                        set_aside = known.set_aside or failure
                        yield question, replace(known, set_aside=set_aside)
                    else:
                        yield question, _with_reply(known, method, reply)
            waiting.clear()

        for question, known in questions:
            key = None
            domains = question.domains & method.declared.domains
            if method.overrides:
                pass
            elif question.from_system is not None or is_blocked(question.text):
                domains = frozenset()
            else:
                domains -= question.domains if known.overriding else known.overruled
            if known.failed is None and domains:
                scoped = replace(question, domains=domains)
                key = scoped._key()
                if key not in replies:
                    batch[key] = scoped
            waiting.append(((question, known), key))
            if not batch or len(batch) == method.declared.capability.batch_size:
                yield from answered()
        yield from answered()


def _code_systems(reply: Reply) -> list[str]:
    """Return the code system of each entity in *reply* that is named by a code."""
    named = (reply,) if isinstance(reply, Match) else reply
    if not isinstance(named, tuple):
        return []
    return [
        one.code[0]
        for one in named
        if isinstance(one, (Match, Candidate)) and one.code is not None
    ]


def _with_reply(known: RowAnswers, method: BoundMethod, reply: Answered) -> RowAnswers:
    """Add what one method said about a row to its answers."""
    domains = method.declared.domains
    if isinstance(reply, Fail):
        return replace(
            known,
            failed=method.name,
            failure=reply.reason,
            cause=cause_of(reply),
        )
    if isinstance(reply, NoOpinion):
        return replace(known, notes=(*known.notes, f"{method.name}: {reply.reason}"))
    if isinstance(reply, Reject):
        rejection = Rejection(method.name, domains, reply.reason, method.overrides)
        return replace(known, rejections=(*known.rejections, rejection))
    new = tuple(
        Answer(method.name, domains, named, overrides=method.overrides)
        if isinstance(named, Match)
        else Answer(method.name, domains, named, named.accept, named.score)
        for named in reply
    )
    return replace(known, answers=known.answers + new)


class Settled(NamedTuple):
    """A row whose decision the rerankers may change.

    Attributes:
        row: The query and context that found the candidates.
        answers: What match() and search() said about it.
        details: The decision, with all candidates of search().
        context: The filters and hints that the rerankers read.
        domains: The domains that the row may match.
    """

    row: Row
    answers: RowAnswers
    details: PipelineResult
    context: ResolutionContext
    domains: frozenset[str]


class CapabilityStep:
    """The custom capabilities of one resolver.

    Args:
        methods: Returns the methods of the open capabilities, in the order of the
            selection.
        runner: Looks up names, IDs and row filters.
        code_lookup: Looks up codes.
        query_preparer: Normalizes the names that capabilities return.
        prefer_group: The built-in preference for groups between tied names.
        is_blocked: Whether a text is blocklisted and names no record of the caller.
        matching_options: Returns the options of the runner for a text in some domains.
        overrides: Whether a declared capability wins over stored names, the blocklist
            and codes. It is known without opening the capabilities.
    """

    def __init__(
        self,
        methods: Callable[[], Sequence[BoundMethod]],
        *,
        runner: MultiPackRunner,
        code_lookup: CodeLookup,
        query_preparer: QueryPreparer,
        prefer_group: Callable[[ResolutionResult], ResolutionResult],
        is_blocked: Callable[[str], bool],
        matching_options: Callable[[str, frozenset[str] | None], dict[str, Any]],
        overrides: bool,
    ) -> None:
        self.overrides = overrides
        self._methods = methods
        self._is_blocked = is_blocked
        self._matching_options = matching_options
        self._runner = runner
        self._code_lookup = code_lookup
        self._query_preparer = query_preparer
        self._prefer_group = prefer_group

    @property
    def methods(self) -> Sequence[BoundMethod]:
        """What to ask. In a forked child, the first use opens the capabilities."""
        return self._methods()

    @property
    def decides(self) -> bool:
        """Whether any capability has a match method."""
        return any(method.kind == "match" for method in self.methods)

    @property
    def suggests(self) -> bool:
        """Whether any capability has a search method."""
        return any(method.kind == "search" for method in self.methods)

    @cached_property
    def candidate_limit(self) -> int:
        """The most candidates that any reranker receives, or 0 without rerankers."""
        return max(
            (
                method.declared.capability.candidate_limit
                for method in self.methods
                if method.kind == "rerank"
            ),
            default=0,
        )

    def reranks(self, policy: MatchPolicy | None) -> bool:
        """Whether a call with *policy* asks any rerank method."""
        return self.candidate_limit > 0 and _accepts_suggestions(policy)

    def cache_key(self, policy: MatchPolicy | None) -> Hashable:
        """Return what a decision depends on besides the text and its context."""
        suggestions = (self.suggests and _accepts_suggestions(policy)) or self.reranks(
            policy
        )
        return suggestions, (policy.preferred or None) if policy is not None else None

    def prepare(self) -> None:
        """Open the capabilities if this process has not, and raise their errors."""
        self._methods()

    @property
    def trace_sink(self) -> TraceSink:
        """The sink that the built-in matching reports to by default."""
        return self._runner.trace_sink

    def start(self) -> CapabilityCall:
        """Return the questions of one public call, which start empty."""
        return CapabilityCall(
            self.methods,
            is_blocked=self._is_blocked,
            check_system=self._code_lookup.validate_system,
        )

    def ask(
        self,
        rows: Sequence[Row],
        *,
        from_system: str | None = None,
        policy: MatchPolicy | None = None,
        deadline: float | None = None,
        trace: TraceSink | None = None,
        call: CapabilityCall | None = None,
    ) -> list[RowAnswers]:
        """Ask about the rows and return the answers for each, in order.

        match() is asked about every distinct question. search() is asked about a row
        for which no match() named an entity, in the domains where none rejected it, if
        it has no stored owner there. About codes of *from_system* and blocklisted texts,
        only the overriding capabilities are asked. Rows with the same text and context
        share a question. A row whose stored data cannot be read is reported as
        unreadable and does not stop the others.
        *call* continues earlier questions, whose replies are used again. No tier
        admits a suggestion, so a *policy* with one asks no search().

        Raises:
            TimeoutError: If *deadline* passes.
        """
        scopes: dict[int, frozenset[str]] = {}
        stored: dict[int, bool] = {}
        unreadable: dict[int, Cause] = {}

        def read[T](into: dict[int, T], index: int, lookup: Callable[[], T]) -> None:
            try:
                into[index] = lookup()
            except (ResolverClosedError, TimeoutError):
                raise
            except Exception as error:
                # A failing store is an error result for its row, as in the runner.
                emit_pipeline_error(trace or self.trace_sink, error)
                unreadable[index] = Cause(error)

        for index, row in enumerate(rows):
            read(scopes, index, partial(self._runner.packs_in_scope, *row))

        call = call or self.start()
        answers = dict.fromkeys(range(len(rows)), RowAnswers())

        def question_about(index: int, domains: frozenset[str]) -> Question:
            query, context = rows[index]
            return Question(query._typed_text, context, domains, from_system)

        def put(open_scopes: dict[int, frozenset[str]], *, exact: bool) -> None:
            questions = [
                question_about(i, domains) for i, domains in open_scopes.items()
            ]
            replies = list(call.ask(questions, exact=exact, deadline=deadline))
            check_deadline(deadline)
            for index, reply in zip(open_scopes, replies, strict=True):
                answers[index] = (
                    reply if exact else reply.after_rejections(answers[index])
                )

        put(scopes, exact=True)
        if self.suggests and _accepts_suggestions(policy):
            open_scopes = {
                index: domains
                for index, scope in scopes.items()
                if not answers[index].answers
                and answers[index].failed is None
                and (domains := answers[index].open_domains(scope))
                and not call.asks_only_overriding(question_about(index, domains))
            }
            for index in open_scopes:
                row = (self.open_query(rows[index], answers[index]), rows[index][1])
                read(stored, index, partial(self._is_stored, row, deadline))
            put(
                {i: open_scopes[i] for i, found in stored.items() if not found},
                exact=False,
            )
        for index, cause in unreadable.items():
            answers[index] = RowAnswers(unreadable=cause)
        return list(answers.values())

    def overriding_answer(
        self,
        text: str,
        context: ResolutionContext | None,
        domains: frozenset[str] | None,
        deadline: float | None = None,
    ) -> RowAnswers | None:
        """Return what the capabilities that override stored names decide about *text*.

        No other capability is asked. The result is None if they decide nothing.
        """
        if not self.overrides:
            return None
        question = Question(
            text,
            context or ResolutionContext(),
            domains or self._runner.available_packs,
        )
        # Only the overriding capabilities are asked about a blocked text.
        asked = self.start().ask(
            [question], exact=True, deadline=deadline, is_blocked=lambda _: True
        )
        (answers,) = asked
        return None if answers.decide_nothing else answers

    def ask_ahead(
        self,
        rows: Sequence[tuple[str, ResolutionContext | None, frozenset[str] | None]],
        *,
        from_system: str | None = None,
        policy: MatchPolicy | None = None,
        deadline: float | None = None,
        call: CapabilityCall | None = None,
    ) -> list[RowAnswers | None]:
        """Ask every method about many rows before the caller decides any of them.

        Pass each item as ``capability_answers=`` to ``ResolveFlow`` for its row, which
        then asks nothing. The rerankers need the candidates of each row, so the rows
        are matched here. Their answers then hold the decision, which :meth:`decide`
        uses.

        Args:
            rows: Text, context and domains of each row.
            from_system: The code system of the texts, or None.
            policy: The rules of the call. With ``min_tier``, only match() is
                asked, because the call refuses every suggestion.
            deadline: Monotonic time after which no further call starts.
            call: Earlier questions to continue, whose replies are used again.

        Returns:
            The answers in row order. The item is None for a row that is decided
            without matching, such as blank text.

        Raises:
            TimeoutError: If *deadline* passes.
        """
        prepared: dict[int, Row] = {}
        for index, (text, context, domains) in enumerate(rows):
            if text.strip():
                with suppress(NormalizationError):
                    prepared[index] = self._query_preparer.prepare_query(
                        text, context, domains
                    )
        call = call or self.start()
        replies = self.ask(
            list(prepared.values()),
            from_system=from_system,
            policy=policy,
            deadline=deadline,
            call=call,
        )
        answers = dict(zip(prepared, replies, strict=True))
        preferred = policy.preferred if policy is not None else frozenset()
        asked: list[int] = []

        def settled() -> Iterator[Settled]:
            for index, row in prepared.items():
                answer = answers[index]
                if answer.failed is not None or answer.unreadable is not None:
                    continue
                if self._is_blocked(row[0].raw_text):
                    continue
                known = replace(answer, preferred=preferred)
                try:
                    details = self.decide(row, known, deadline=deadline)
                except (ResolverClosedError, TimeoutError):
                    raise
                except Exception as error:
                    emit_pipeline_error(self.trace_sink, error)
                    answers[index] = RowAnswers(unreadable=Cause(error))
                    continue
                known = self.with_failure(known, details.result, row[1], policy)
                if known.failed is not None:
                    answers[index] = known
                    continue
                asked.append(index)
                yield self.settled(row, known, details)

        if from_system is None and self.reranks(policy):
            reranked = self.rerank(
                settled(), policy=policy, deadline=deadline, call=call
            )
            for place, reply in enumerate(reranked):
                answers[asked[place]] = reply
        return [answers.get(index) for index in range(len(rows))]

    def with_failure(
        self,
        answers: RowAnswers,
        result: ResolutionResult,
        context: ResolutionContext,
        policy: MatchPolicy | None,
    ) -> RowAnswers:
        """Return *answers*, failed if they set a failure aside that matters.

        It does not matter if *result* is an entity of a domain that the call names.
        """
        if answers.set_aside is None or result.status is ResolutionStatus.ERROR:
            return answers
        if policy is not None:
            result = policy.apply(result, get_entity=self._code_lookup.get_entity)
        if (
            result.is_resolved
            and result.pack_id is not None
            and not context._is_guest(result.pack_id)
        ):
            return answers
        return answers.with_failure()

    def settled(
        self, row: Row, answers: RowAnswers, details: PipelineResult
    ) -> Settled:
        """Return what the rerankers are asked about for a whole value."""
        return Settled(row, answers, details, row[1], self._runner.packs_in_scope(*row))

    def rerank(
        self,
        rows: Iterable[Settled],
        *,
        policy: MatchPolicy | None = None,
        deadline: float | None = None,
        call: CapabilityCall,
    ) -> Iterator[RowAnswers]:
        """Ask the rerankers, and yield the answers for each row, in order.

        A row is asked about if it has candidates, and no stored name, no stored code
        and no match() settles it. *policy* can settle a tie between stored names. The
        rows are read as the batches need them, so that the candidates of only one
        batch are kept.

        Raises:
            TimeoutError: If *deadline* passes.
        """
        most = max(
            (
                method.declared.capability.batch_size
                for method in self.methods
                if method.kind == "rerank"
            ),
            default=1,
        )
        waiting: list[tuple[RowAnswers, Ranking | None]] = []

        def finished() -> Iterator[RowAnswers]:
            call.rerank([r for _, r in waiting if r is not None], deadline=deadline)
            for known, ranking in waiting:
                if ranking is None:
                    yield known
                elif ranking.failed is not None:
                    yield replace(
                        known,
                        failed=ranking.failed,
                        failure=ranking.failure,
                        cause=ranking.cause,
                    )
                else:
                    yield replace(known, reranking=ranking.finish())
            waiting.clear()

        open_rows = 0
        for one in rows:
            ranking = None
            answers = one.answers
            if self._is_open(one, policy):
                try:
                    ranking = self._ranking(one, deadline=deadline)
                    open_rows += 1
                except (ResolverClosedError, TimeoutError):
                    raise
                except Exception as error:
                    emit_pipeline_error(self.trace_sink, error)
                    answers = replace(answers, unreadable=Cause(error))
            settled = replace(answers, settled=one.details.result)
            waiting.append((settled, ranking))
            if open_rows == most:
                yield from finished()
                open_rows = 0
        yield from finished()

    def _is_open(self, one: Settled, policy: MatchPolicy | None) -> bool:
        answers, result = one.answers, one.details.result
        if (answers.exact and answers.answers) or not answers.open_domains(one.domains):
            return False
        if policy is not None:
            result = policy.apply(result, get_entity=self._code_lookup.get_entity)
        return is_open(result)

    def _ranking(self, one: Settled, *, deadline: float | None) -> Ranking:
        """Collect the candidates of a row for the rerankers."""
        result = one.details.result
        candidates = tuple(self._readable(self._pool(one, deadline=deadline)))
        answer = next(
            (
                c
                for c in candidates
                if result.is_resolved and c.entity_id == result.entity_id
            ),
            None,
        )
        question = Question(
            one.row[0]._typed_text,
            one.context,
            one.answers.open_domains(one.domains),
            candidates=candidates,
            answer=answer,
        )
        return Ranking(question, match_levels(question))

    def _pool(self, one: Settled, *, deadline: float | None) -> list[CandidateSummary]:
        """Return the listed candidates of a row, then the others, best first.

        The others come from a wider search, because the budget of the matching is
        small. The decision does not depend on them.
        """
        _, context = one.row
        query = self.open_query(one.row, one.answers)
        found = self._runner.resolve_detailed(
            query,
            context,
            deadline=deadline,
            trace_sink=NullTraceSink(),
            _ranked=True,
            _budget=self.candidate_limit,
        )
        check_deadline(deadline)
        wider = {c.entity_id: _summarized(c) for c in found.candidates or ()}
        pool = {c.entity_id: c for c in one.details.result.candidates}
        if any(c.match_tier in EXACT_TIERS for c in pool.values()):
            # No budget limits these, so none is missing.
            read = partial(self._get_entity, deadline=deadline)
            stored = self._runner.stored_text(query, context, deadline=deadline)
            for owner in stored.owners:
                if owner.entity_id not in pool:
                    pool[owner.entity_id] = wider.get(owner.entity_id) or owner_summary(
                        owner, read
                    )
        names = {answer.capability for answer in one.answers.answers}
        searched = [
            _summarized(c)
            for c in one.details.candidates or ()
            if c.sources and c.sources[0].source_name in names
        ]
        searched.sort(key=lambda c: c.score or 0.0, reverse=True)
        for candidate in (*searched, *wider.values()):
            pool.setdefault(candidate.entity_id, candidate)
        return list(pool.values())

    def _readable(
        self, candidates: Sequence[CandidateSummary]
    ) -> Iterator[CandidateSummary]:
        """Add the name and type of each candidate, and let it read its record."""
        by_pack: dict[str, set[str]] = defaultdict(set)
        for candidate in candidates:
            if candidate.canonical_name is None or candidate.entity_type is None:
                by_pack[candidate.pack_id or ""].add(candidate.entity_id)
        names: dict[tuple[str | None, str], dict[str, str]] = defaultdict(dict)
        for pack_id, ids in by_pack.items():
            store = self._runner.store_for_domain(pack_id)
            for entity_id, name in store.canonical_names_by_id(ids).items():
                names[pack_id, entity_id]["canonical_name"] = name
            for entity_id, kind in store.entity_types_by_id(ids).items():
                names[pack_id, entity_id]["entity_type"] = kind
        for candidate in candidates:
            key = candidate.pack_id, candidate.entity_id
            named = (
                candidate.model_copy(update=names[key]) if key in names else candidate
            )
            yield named._readable(partial(self._code_lookup.get_entity, *key))

    def rerank_suggestions(
        self,
        text: str,
        candidates: Sequence[CandidateSummary],
        levels: Mapping[str, int],
        *,
        context: ResolutionContext,
        domains: frozenset[str],
        deadline: float | None,
    ) -> Ranking:
        """Ask the rerankers about the suggestions for a text that may be half typed.

        A reply that comes after *deadline* counts, because the caller has waited for it.

        Raises:
            TimeoutError: If a reranker has to start after *deadline*.
        """
        found = tuple(self._readable(candidates))
        ranking = Ranking(
            Question(text, context, domains, candidates=found, is_prefix=True),
            levels,
        )
        self.start().rerank([ranking], deadline=deadline)
        return ranking

    def _is_stored(self, row: Row, deadline: float | None) -> bool:
        stored = self._runner.stored_text(*row, deadline=deadline)
        check_deadline(deadline)
        return bool(stored.owners) or stored.hidden_code

    def open_query(self, row: Row, answers: RowAnswers) -> Query:
        """Return the query without the domains in which a capability rejected it.

        A text rejected everywhere keeps its domains, which give the guesses that
        its result lists.
        """
        query, context = row
        if not answers.rejections:
            return query
        scope = self._runner.packs_in_scope(query, context)
        left = answers.open_domains(scope)
        if not left or left == scope:
            return query
        return query.model_copy(update={"domains": left})

    def match(
        self,
        row: Row,
        domains: frozenset[str] | None,
        trace_sink: TraceSink | None,
        *,
        deadline: float | None = None,
    ) -> PipelineResult:
        """Return the built-in match of a row in *domains*."""
        query, context = row
        details = self._runner.resolve_detailed(
            query.model_copy(update={"domains": domains}),
            context,
            deadline=deadline,
            trace_sink=trace_sink,
            **self._matching_options(query.raw_text, domains),
        )
        details.result = self._prefer_group(details.result)
        return details

    def decide(
        self,
        row: Row,
        answers: RowAnswers,
        *,
        match: BuiltIn | None = None,
        built: ResolutionResult | None = None,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
    ) -> PipelineResult:
        """Match one row, unless *built* gives its match, and settle its answers.

        *match* returns what decides the row without capabilities, in some domains.
        The default is :meth:`match`.

        Raises:
            TimeoutError: If a lookup has to start after *deadline*.
        """
        match = match or partial(self.match, row, deadline=deadline)

        def match_open() -> PipelineResult:
            if built is not None:
                return PipelineResult(result=built)
            return match(self.open_query(row, answers).domains, trace_sink)

        return self.settle(
            row,
            answers,
            match=match_open,
            guess=partial(match, row[0].domains, NullTraceSink()),
            trace=trace_sink if trace_sink is not None else self.trace_sink,
            deadline=deadline,
        )

    def settle(
        self,
        row: Row,
        answers: RowAnswers,
        *,
        match: Callable[[], PipelineResult],
        guess: Callable[[], PipelineResult],
        trace: TraceSink,
        deadline: float | None = None,
    ) -> PipelineResult:
        """Combine the answers for one row with its merged built-in result.

        *match* returns the built-in result. It is not called if an overriding answer
        names an entity that the row may match, because then nothing else counts.
        *guess* returns the built-in result in every domain of the row. It is called if
        a domain rejected the text and the others have no match.

        Raises:
            TimeoutError: If a lookup has to start after *deadline*.
        """
        if not answers.answered:
            return match()
        query, context = row
        read = partial(self._get_entity, deadline=deadline)
        prefer = partial(self._prefer, preferred=answers.preferred, get_entity=read)
        scope = self._runner.packs_in_scope(query, context)
        # A mention may mean anything that the call allows. What detection adds
        # to that is evidence, so an answer beyond it is a contradiction.
        mention = answers.mention
        wide, filters = (
            (scope, context) if mention is None else (mention.domains, mention.context)
        )
        requested = wide
        open_scope = answers.open_domains(scope)
        some_rejected, all_rejected = open_scope != scope, not open_scope
        if mention is not None and all_rejected:
            # Detection is no evidence in a domain that is ruled out, so the text is
            # read as resolve() reads it.
            query = query.model_copy(update={"domains": wide})
            scope, context, mention = wide, filters, None
        if not answers.exact:
            # Suggestions count only where the text is not rejected.
            scope, wide = answers.open_domains(scope), answers.open_domains(wide)
        chosen: dict[str | None, tuple[str, ...]] = {}

        def prefer_owner(owners: ResolutionResult) -> ResolutionResult:
            owner = prefer(owners)
            if owner._applied_rules:
                chosen[owner.entity_id] = owner._applied_rules
            return owner

        hits: list[CapabilityHit] = []
        unknown = False
        excluded: list[tuple[Answer, list[tuple[str, str]]]] = []
        outside: list[str] = []
        for answer in answers.answers:
            # An overriding rejection leaves nothing to say about its domains.
            overruled = frozenset() if answer.overrides else answers.overruled
            domains = answer.domains - overruled
            found = self._find(
                answer,
                wide & domains,
                filters,
                prefer=prefer_owner,
                deadline=deadline,
            )
            located = [
                _hit(answer, pack_id, entity_id)
                for pack_id, entity_id in self._runner.retain_in_scope(
                    query,
                    context,
                    [hit for hit in found if hit[0] in scope],
                    deadline=deadline,
                )
            ]
            if mention is not None:
                inside = {hit.entity_id for hit in located}
                located += [
                    _hit(answer, pack_id, entity_id, outside=True)
                    for pack_id, entity_id in self._runner.retain_in_scope(
                        query, filters, found, deadline=deadline
                    )
                    if entity_id not in inside
                ]
            hits += located
            if not located and answer.accepted:
                # An entity that the row's filters exclude is still known.
                anywhere = partial(
                    self._find,
                    answer,
                    context=ResolutionContext(),
                    prefer=prefer,
                    deadline=deadline,
                )
                known = found or anywhere(domains)
                if filters._is_guest(*(answer.domains & requested)) and not any(
                    self._runner.exists_for(hit, filters) for hit in known
                ):
                    # The answer is about a domain that the call does not name.
                    continue
                if known:
                    excluded.append((answer, known))
                elif not anywhere(overruled):
                    unknown = True
                    others = self._runner.available_packs - answer.domains
                    if others and (elsewhere := anywhere(others)):
                        outside.append(_domain_rule(answer, elsewhere))
        if answers.overriding and hits:
            built = PipelineResult(result=_UNSEARCHED.model_copy())
        else:
            built = match()
            # A preference belongs to the built-in result. It must not settle a
            # conflict between that result and a capability.
            built.result = prefer(built.result)
        settled = settle(
            built,
            CapabilityEvidence(
                exact=answers.exact,
                stored=self._runner.stored_text(query, context, deadline=deadline)
                if answers.exact and not answers.overriding
                else StoredText(),
                hits=tuple(hits),
                unknown=unknown,
                filtered=bool(excluded),
                rejected_domains=answers.rejected_domains,
                some_rejected=some_rejected,
                all_rejected=all_rejected,
            ),
            get_entity=read,
        )
        if some_rejected and settled.result.status is ResolutionStatus.NO_MATCH:
            settled = list_guesses(settled, built if all_rejected else guess())
        result = settled.result
        if result.is_resolved and result.reasons in _CAPABILITY_REASONS:
            result._applied_rules = chosen.get(result.entity_id, ())
        elif excluded and ReasonCode.FILTERED_BY_CONSTRAINT in result.reasons:
            rules = [
                rule
                for answer, known in excluded
                for rule in self._filter_rules(
                    answer, known, query, filters, requested=requested
                )
            ]
            result = result.model_copy()
            result._applied_rules = tuple(
                dict.fromkeys((*result._applied_rules, *rules))
            )
            settled.result = result
        elif outside and not _NAMES_UNKNOWN.isdisjoint(result.reasons):
            settled.result = result.model_copy()
            settled.result._applied_rules = tuple(dict.fromkeys(outside))
        if trace_enabled(trace):
            trace.emit(_trace_event(answers, settled.result))
        return settled

    def _filter_rules(
        self,
        answer: Answer,
        known: list[tuple[str, str]],
        query: Query,
        context: ResolutionContext,
        *,
        requested: frozenset[str],
    ) -> list[str]:
        """Name the filters of the call that exclude the entity of *answer*."""
        trace = MemoryTraceSink()
        searched, others = [], []
        for hit in known:
            inside = hit[0] in requested and self._runner.exists_for(hit, context)
            (searched if inside else others).append(hit)
        self._runner.retain_in_scope(query, context, searched, trace=trace)
        outside = self._runner.retain_in_scope(
            query, context._with_scopes(None), others, trace=trace
        )
        if outside:
            emit_constraint_applied(trace, "domain", filtered=len(outside))
        return filter_rules(
            trace.get_events(), removed=f'the answer of "{answer.capability}"'
        )

    def _prefer(
        self,
        result: ResolutionResult,
        *,
        preferred: frozenset[tuple[str | None, str]],
        get_entity: GetEntity,
    ) -> ResolutionResult:
        """Settle a tie between the owners of one name, as built-in matching does."""
        policy = MatchPolicy(weakest=None, preferred=preferred)
        return policy.apply(self._prefer_group(result), get_entity=get_entity)

    def _get_entity(
        self, pack_id: str | None, entity_id: str, *, deadline: float | None
    ) -> EntityRecord | None:
        check_deadline(deadline)
        return self._code_lookup.get_entity(pack_id, entity_id)

    def _find(
        self,
        answer: Answer,
        packs: frozenset[str],
        context: ResolutionContext,
        *,
        prefer: Callable[[ResolutionResult], ResolutionResult],
        deadline: float | None,
    ) -> list[tuple[str, str]]:
        """Look one entity up in *packs*, by the built-in exact rules."""
        check_deadline(deadline)
        named = answer.named
        if named.code is not None:
            found, _ = self._code_lookup._matches(
                *named.code, context, domains=packs, deadline=deadline
            )
            return [(pack_id, eid) for pack_id, eid in found if pack_id is not None]
        if not packs:
            return []
        if named.id is not None:
            return self._runner.find_id(named.id, packs, deadline=deadline)
        assert named.name is not None
        try:
            query, _ = self._query_preparer.prepare_query(
                named.name, context, None, cut=False
            )
        except NormalizationError:
            return []
        return self._runner.find_name(
            query, context, packs, break_tie=prefer, deadline=deadline
        )


def _domain_rule(answer: Answer, found: list[tuple[str, str]]) -> str:
    """Say that a capability named an entity outside the domains of its answers."""
    allowed, held = (
        " and ".join(map(repr, sorted(domains)))
        for domains in (answer.domains, {pack_id for pack_id, _ in found})
    )
    return (
        f'The answer of "{answer.capability}" is an entity of the domain {held}. '
        f"ForDomain limits its answers to {allowed}."
    )


def _accepts_suggestions(policy: MatchPolicy | None) -> bool:
    """Whether a call accepts what search() and rerank() suggest. No tier does."""
    return policy is None or policy.weakest is None


def _summarized(candidate: FoundCandidate) -> CandidateSummary:
    return build_candidate_summary(candidate).model_copy(
        update={"pack_id": candidate._origin_pack_id}
    )


def _hit(
    answer: Answer, pack_id: str, entity_id: str, *, outside: bool = False
) -> CapabilityHit:
    field, value = answer.reference
    return CapabilityHit(
        capability=answer.capability,
        pack_id=pack_id,
        entity_id=entity_id,
        field=field,
        value=value,
        score=answer.score,
        accepted=answer.accepted,
        outside=outside and not answer.overrides,
    )


def _trace_event(answers: RowAnswers, result: ResolutionResult) -> TraceEvent:
    return TraceEvent(
        event_type=EventType.DECIDED,
        source="capabilities",
        data={
            "status": result.status.value,
            "reasons": [reason.value for reason in result.reasons],
            "answers": [
                {
                    "capability": answer.capability,
                    "field": answer.reference[0],
                    "value": answer.reference[1],
                    "score": answer.score,
                    "accepted": answer.accepted,
                }
                for answer in answers.answers
            ],
            "rejected_by": [reply.capability for reply in answers.rejections],
        },
    )
