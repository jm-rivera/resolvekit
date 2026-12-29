"""Ask the custom matchers, and look their answers up in the loaded data.

The engine never calls a user's function. ``ask`` runs before matching and takes
any number of rows. ``settle`` then combines the answers of one row with its
built-in result.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Hashable, Iterator, Sequence
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, cast

from resolvekit.capabilities import Fail, Match, Matcher, Question, Reject
from resolvekit.capabilities._declarations import Ask
from resolvekit.core.api.query.match_policy import MatchPolicy
from resolvekit.core.engine.interfaces import PipelineResult
from resolvekit.core.engine.settle import (
    GetEntity,
    MatcherEvidence,
    MatcherHit,
    StoredText,
    is_open,
    list_guesses,
    settle,
)
from resolvekit.core.explain.events import EventType, TraceEvent
from resolvekit.core.explain.helpers import emit_pipeline_error, trace_enabled
from resolvekit.core.explain.sink import NullTraceSink
from resolvekit.core.linking.exact_code import check_deadline
from resolvekit.core.model import (
    EntityRecord,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.model.matcher_answers import Answer, Rejection, RowAnswers
from resolvekit.core.model.result import Cause
from resolvekit.core.util.normalization import NormalizationError

if TYPE_CHECKING:
    from resolvekit.capabilities._compiler import BoundMatcher
    from resolvekit.core.api.query.codes import CodeLookup
    from resolvekit.core.api.query.prepare import QueryPreparer
    from resolvekit.core.engine import MultiPackRunner
    from resolvekit.core.explain import TraceSink

logger = logging.getLogger(__name__)

_MATCHER_REASONS = ((ReasonCode.MATCHER_EXACT,), (ReasonCode.MATCHER_SUGGESTION,))

# A prepared text with its row filters. The text is the query's ``raw_text``, and
# the filters are the query's domains and the context.
type Row = tuple[Query, ResolutionContext]

# What a function said about one question.
type Reply = tuple[Match, ...] | Reject | Fail

# A question about a row, with the answers that it has so far.
type _Asked = tuple[Question, RowAnswers]


def question_key(question: Question) -> Hashable:
    """Return what makes a question distinct: its text, context and domains."""
    return question.text, question.context._cache_key(), question.domains


class MatcherCall:
    """The questions that one public call sends to its matchers.

    Each function sees a question once, however many rows or documents raise it and
    however often ``ask`` is called. A failed question is not sent again either.
    """

    def __init__(
        self,
        exact: Sequence[BoundMatcher],
        inexact: Sequence[BoundMatcher],
        rerank: Sequence[BoundMatcher] = (),
    ) -> None:
        self._exact = exact
        self._inexact = inexact
        self._rerank = rerank
        self._replies: dict[tuple[str, str], dict[Hashable, Reply]] = {}

    @property
    def answered_by(self) -> tuple[str, ...]:
        """The matchers that gave an answer or failed, in the order of asking."""
        return tuple(
            name
            for (name, _), replies in self._replies.items()
            if any(reply for reply in replies.values())
        )

    def ask(
        self,
        questions: Sequence[Question],
        *,
        exact: bool,
        deadline: float | None = None,
    ) -> Iterator[RowAnswers]:
        """Ask the exact or the inexact matchers, and yield the answers in order.

        A batch is sent when the caller needs an answer from it, so the answers
        that arrive before *deadline* can be used before it.

        Args:
            questions: Each text with its context and the domains it may match. A
                matcher receives those of the domains in which its answers count,
                and is not asked if there are none.
            exact: Which kind of matcher to ask.
            deadline: Checked before each call. A running function is not stopped.

        Raises:
            TimeoutError: If a call has to start after *deadline*.
        """
        asked: Iterator[_Asked] = ((question, RowAnswers()) for question in questions)
        for bound in self._exact if exact else self._inexact:
            asked = self._add_answers(bound, asked, deadline)
        for _, answers in asked:
            yield replace(answers, exact=exact and answers.answered)

    def rank(
        self, questions: Sequence[Question], *, deadline: float | None = None
    ) -> Iterator[RowAnswers]:
        """Ask about the candidates of *questions*, and yield the answers in order."""
        asked: Iterator[_Asked] = ((question, RowAnswers()) for question in questions)
        for bound in self._rerank:
            asked = self._add_answers(bound, asked, deadline)
        for _, answers in asked:
            yield answers

    def _add_answers(
        self, bound: BoundMatcher, questions: Iterator[_Asked], deadline: float | None
    ) -> Iterator[_Asked]:
        """Add the answers of one matcher to the questions, a batch at a time."""
        matcher = bound.matcher
        replies = self._replies.setdefault((matcher.name, matcher.evidence), {})
        # A row has no key when the matcher is not asked about it.
        waiting: list[tuple[_Asked, Hashable | None]] = []
        batch: dict[Hashable, Question] = {}

        def answered() -> Iterator[_Asked]:
            if batch:
                check_deadline(deadline)
                reply = _call(matcher, list(batch.values()))
                replies.update(zip(batch, reply, strict=True))
                batch.clear()
            for (question, known), key in waiting:
                if key is None:
                    yield question, known
                else:
                    yield question, _with_reply(known, bound, replies[key])
            waiting.clear()

        for question, known in questions:
            key = None
            domains = question.domains & bound.domains
            if known.failed is None and domains:
                scoped = replace(question, domains=domains)
                key = question_key(scoped)
                if key not in replies:
                    batch[key] = scoped
            waiting.append(((question, known), key))
            if not batch or len(batch) == matcher.batch_size:
                yield from answered()
        yield from answered()


def _with_reply(known: RowAnswers, bound: BoundMatcher, reply: Reply) -> RowAnswers:
    """Add what one matcher said about a row to its answers."""
    matcher = bound.matcher
    if isinstance(reply, Fail):
        return replace(known, failed=matcher.name, failure=reply.reason)
    if isinstance(reply, Reject):
        rejection = Rejection(matcher.name, bound.domains, reply.reason)
        return replace(known, rejections=(*known.rejections, rejection))
    new = tuple(
        Answer(
            matcher.name,
            bound.domains,
            matcher.accept_from
            if match._accept is None
            else (0.0 if match._accept else math.inf),
            match,
        )
        for match in reply
    )
    return replace(known, answers=known.answers + new)


class MatcherStep:
    """The custom matchers of one resolver.

    Args:
        matchers: The matchers, in the order of the selection.
        runner: Looks up names, IDs and row filters.
        code_lookup: Looks up codes.
        query_preparer: Normalizes the names that matchers return.
        prefer_group: The built-in preference for groups between tied names.
    """

    def __init__(
        self,
        matchers: Sequence[BoundMatcher],
        *,
        runner: MultiPackRunner,
        code_lookup: CodeLookup,
        query_preparer: QueryPreparer,
        prefer_group: Callable[[ResolutionResult], ResolutionResult],
    ) -> None:
        self._exact = [m for m in matchers if m.matcher.evidence == "exact"]
        self._inexact = [m for m in matchers if m.matcher.evidence == "inexact"]
        self._rerank = [m for m in matchers if m.matcher.evidence == "rerank"]
        self._runner = runner
        self._code_lookup = code_lookup
        self._query_preparer = query_preparer
        self._prefer_group = prefer_group

    @property
    def suggests(self) -> bool:
        """Whether any of the matchers is inexact."""
        return bool(self._inexact or self._rerank)

    @property
    def reranks(self) -> bool:
        return bool(self._rerank)

    @property
    def decides(self) -> bool:
        """Whether any of the matchers is exact."""
        return bool(self._exact)

    @property
    def trace_sink(self) -> TraceSink:
        """The sink that the built-in matching reports to by default."""
        return self._runner.trace_sink

    def start(self) -> MatcherCall:
        """Return the questions of one public call, which start empty."""
        return MatcherCall(self._exact, self._inexact, self._rerank)

    def ask(
        self,
        rows: Sequence[Row],
        *,
        suggestions: bool = True,
        deadline: float | None = None,
        trace: TraceSink | None = None,
        call: MatcherCall | None = None,
    ) -> list[RowAnswers]:
        """Ask about the rows and return the answers for each, in order.

        Exact matchers are asked about every distinct question. Inexact ones are
        asked about a row for which no exact matcher named an entity, in the domains
        where none rejected it, if it has no stored owner there. Rows with the same
        text and context share a question. A row whose stored data cannot be read is
        reported as unreadable and does not stop the others.
        *call* continues earlier questions, whose replies are used again. Without
        *suggestions*, no inexact matcher is asked.

        Raises:
            TimeoutError: If *deadline* passes.
        """
        scopes: dict[int, frozenset[str]] = {}
        stored: dict[int, bool] = {}
        unreadable: dict[int, Cause] = {}

        def read[T](into: dict[int, T], index: int, lookup: Callable[[], T]) -> None:
            try:
                into[index] = lookup()
            except TimeoutError:
                raise
            except Exception as error:
                # A failing store is an error result for its row, as in the runner.
                emit_pipeline_error(trace or self.trace_sink, error)
                unreadable[index] = Cause(error)

        for index, row in enumerate(rows):
            read(scopes, index, partial(self._runner.packs_in_scope, *row))

        call = call or self.start()
        answers = dict.fromkeys(range(len(rows)), RowAnswers())

        def put(open_scopes: dict[int, frozenset[str]], *, exact: bool) -> None:
            questions = [
                Question(rows[i][0].raw_text, rows[i][1], domains)
                for i, domains in open_scopes.items()
            ]
            replies = list(call.ask(questions, exact=exact, deadline=deadline))
            check_deadline(deadline)
            for index, reply in zip(open_scopes, replies, strict=True):
                answers[index] = (
                    reply if exact else reply.after_rejections(answers[index])
                )

        put(scopes, exact=True)
        if self._inexact and suggestions:
            open_scopes = {
                index: domains
                for index, scope in scopes.items()
                if not answers[index].answers
                and answers[index].failed is None
                and (domains := answers[index].open_domains(scope))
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
        if self._rerank and suggestions:
            self._rank(rows, answers, call, deadline)
        return list(answers.values())

    def _rank(
        self,
        rows: Sequence[Row],
        answers: dict[int, RowAnswers],
        call: MatcherCall,
        deadline: float | None,
    ) -> None:
        """Match the rows that nothing settled, and ask rerank() about them."""
        questions: dict[int, Question] = {}
        for index, row in enumerate(rows):
            known = answers[index]
            if known.failed or known.unreadable or (known.exact and known.answers):
                continue
            query, context = row
            opened = self.open_query(row, known)
            if known.answered:
                built = self._runner.resolve_detailed(
                    opened, context, deadline=deadline, trace_sink=NullTraceSink()
                )
            else:
                built = PipelineResult(
                    result=self._runner.resolve(opened, context, deadline=deadline)
                )
            built.result = self._prefer_group(built.result)
            result = self.settle(
                row, known, built, trace=NullTraceSink(), deadline=deadline
            ).result
            answers[index] = replace(known, settled=result)
            if is_open(result):
                questions[index] = Question(
                    query.raw_text,
                    context,
                    self._runner.packs_in_scope(opened, context),
                    result.candidates,
                )
        replies = call.rank(list(questions.values()), deadline=deadline)
        for index, reply in zip(questions, replies, strict=True):
            known = answers[index]
            if reply.failed is not None:
                answers[index] = replace(
                    known, failed=reply.failed, failure=reply.failure
                )
            elif reply.answered:
                answers[index] = replace(known, ranking=reply)

    def _is_stored(self, row: Row, deadline: float | None) -> bool:
        stored = self._runner.stored_text(*row, deadline=deadline)
        check_deadline(deadline)
        return bool(stored.owners) or stored.hidden_code

    def open_query(self, row: Row, answers: RowAnswers) -> Query:
        """Return the query without the domains in which a matcher rejected it.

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

    def settle(
        self,
        row: Row,
        answers: RowAnswers,
        built: PipelineResult,
        *,
        trace: TraceSink,
        deadline: float | None = None,
    ) -> PipelineResult:
        """Combine the answers for one row with its merged built-in result.

        Raises:
            TimeoutError: If a lookup has to start after *deadline*.
            UnknownCodeSystemError: If an answer uses a code system that no loaded
                domain has.
        """
        if not answers.answered:
            return built
        query, context = row
        read = partial(self._get_entity, deadline=deadline)
        prefer = partial(self._prefer, preferred=answers.preferred, get_entity=read)
        # A preference belongs to the built-in result. It must not settle a conflict
        # between that result and a matcher.
        built.result = prefer(built.result)
        scope = self._runner.packs_in_scope(query, context)
        # A mention may mean anything that the call allows. What detection adds
        # to that is evidence, so an answer beyond it is a contradiction.
        mention = answers.mention
        wide, filters = (
            (scope, context) if mention is None else (mention.domains, mention.context)
        )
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

        hits: list[MatcherHit] = []
        unknown = filtered = False
        for answer in answers.answers:
            found = self._find(
                answer.match,
                wide & answer.domains,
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
            score = answer.match.score
            if not located and (score is None or score >= (answer.accept_from or 0.0)):
                # An entity that the row's filters exclude is still known.
                known = bool(found) or bool(
                    self._find(
                        answer.match,
                        answer.domains,
                        ResolutionContext(),
                        prefer=prefer,
                        deadline=deadline,
                    )
                )
                filtered |= known
                unknown |= not known
        settled = settle(
            built,
            MatcherEvidence(
                exact=answers.exact,
                stored=self._runner.stored_text(query, context, deadline=deadline)
                if answers.exact
                else StoredText(),
                hits=tuple(hits),
                unknown=unknown,
                filtered=filtered,
                rejected_domains=answers.rejected_domains,
                some_rejected=some_rejected,
                all_rejected=all_rejected,
            ),
            get_entity=read,
        )
        if some_rejected and settled.result.status is ResolutionStatus.NO_MATCH:
            settled = list_guesses(
                settled,
                built
                if all_rejected
                else self._runner.resolve_detailed(
                    *row, deadline=deadline, trace_sink=NullTraceSink()
                ),
            )
        result = settled.result
        if result.is_resolved and result.reasons in _MATCHER_REASONS:
            result._applied_rules = chosen.get(result.entity_id, ())
        if trace_enabled(trace):
            trace.emit(_trace_event(answers, settled.result))
        return settled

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
        match: Match,
        packs: frozenset[str],
        context: ResolutionContext,
        *,
        prefer: Callable[[ResolutionResult], ResolutionResult],
        deadline: float | None,
    ) -> list[tuple[str, str]]:
        """Look one match up in *packs*, by the built-in exact rules."""
        check_deadline(deadline)
        if match.code is not None:
            system, value = match.code
            self._code_lookup.validate_system(system)
            found, _ = self._code_lookup._matches(
                system, value, context, domains=packs, deadline=deadline
            )
            return [(pack_id, eid) for pack_id, eid in found if pack_id is not None]
        if not packs:
            return []
        if match.id is not None:
            return self._runner.find_id(match.id, packs, deadline=deadline)
        assert match.name is not None
        try:
            query, _ = self._query_preparer.prepare_query(
                match.name, context, None, cut=False
            )
        except NormalizationError:
            return []
        return self._runner.find_name(
            query, context, packs, break_tie=prefer, deadline=deadline
        )


def _hit(
    answer: Answer, pack_id: str, entity_id: str, *, outside: bool = False
) -> MatcherHit:
    field, value = answer.reference
    return MatcherHit(
        matcher=answer.matcher,
        pack_id=pack_id,
        entity_id=entity_id,
        field=field,
        value=value,
        score=answer.match.score,
        accept_from=answer.accept_from,
        outside=outside and not answer.match.overrides,
        overrides=answer.match.overrides,
    )


def _trace_event(answers: RowAnswers, result: ResolutionResult) -> TraceEvent:
    return TraceEvent(
        event_type=EventType.DECIDED,
        source="matchers",
        data={
            "status": result.status.value,
            "reasons": [reason.value for reason in result.reasons],
            "answers": [
                {
                    "matcher": answer.matcher,
                    "field": answer.reference[0],
                    "value": answer.reference[1],
                    "score": answer.match.score,
                    "accept_from": answer.accept_from,
                }
                for answer in answers.answers
            ],
            "rejected_by": [reply.matcher for reply in answers.rejections],
        },
    )


def _call(matcher: Matcher | Ask, questions: list[Question]) -> list[Reply]:
    """Call the function once. If it raises, log why and fail every question."""
    try:
        return _checked(matcher, len(questions), matcher.function(questions))
    except Exception as error:  # The function is the user's code, so any is possible.
        if isinstance(error, AttributeError) and isinstance(error.obj, Question):
            error.add_note(
                "A matcher receives Question objects. Read the text from question.text."
            )
        logger.warning("Matcher %r failed", matcher.name, exc_info=True)
        batch = "" if len(questions) == 1 else f" in a batch of {len(questions)}"
        return [Fail(f"{type(error).__name__}{batch}")] * len(questions)


def _checked(matcher: Matcher | Ask, asked: int, reply: object) -> list[Reply]:
    """Copy a function's reply to *asked* questions, or raise if it is not valid.

    The errors go to the log, so they count the faults and leave out the texts.
    """
    if not isinstance(reply, (list, tuple)):
        raise TypeError(
            "a matcher must return a list with one entry for each question, in the "
            f"same order, got {type(reply).__name__}"
        )
    if len(reply) != asked:
        raise ValueError(f"the reply has {len(reply)} entries for {asked} questions")
    found = [entry for entry in reply if isinstance(entry, (list, tuple))]
    rejected = sum(isinstance(entry, Reject) for entry in reply)
    failed = sum(isinstance(entry, Fail) for entry in reply)
    if wrong := asked - len(found) - rejected - failed:
        raise TypeError(
            f"{wrong} of {asked} entries are not a list of Match objects, Reject() "
            "or Fail()"
        )
    if matcher.evidence == "rerank" and any(
        isinstance(m, Match) and (m.score is None or m.id is None)
        for entry in found
        for m in entry
    ):
        raise TypeError("rerank() returns Candidate objects with an id")
    if rejected and matcher.evidence == "inexact":
        raise ValueError(
            f"{rejected} of {asked} entries are Reject(), and only an exact matcher "
            "can reject"
        )
    given = [match for entry in found for match in entry]
    total = len(given)
    matches = [match for match in given if isinstance(match, Match)]
    if wrong := total - len(matches):
        raise TypeError(f"{wrong} of {total} matches are not Match objects")
    unscored = sum(match.score is None for match in matches)
    if matcher.evidence == "inexact" and unscored:
        raise ValueError(
            f"{unscored} of {total} matches have no score, and an inexact matcher "
            "needs one"
        )
    if matcher.evidence == "exact" and (wrong := total - unscored):
        raise ValueError(
            f"{wrong} of {total} matches have a score, and an exact matcher takes none"
        )
    return [
        entry
        if isinstance(entry, (Reject, Fail))
        else tuple(match for match in entry if isinstance(match, Match))
        for entry in cast("Sequence[Reply]", reply)  # Checked above.
    ]
