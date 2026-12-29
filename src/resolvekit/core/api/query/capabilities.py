"""Ask the custom capabilities, and look their answers up in the loaded data.

The engine never calls a user's method. ``ask`` runs before matching and takes
any number of rows. ``settle`` then combines the answers of one row with its
built-in result.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Hashable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Literal

from resolvekit.capabilities import Candidate, Fail, Match, Question, Reject
from resolvekit.capabilities._declarations import Raised
from resolvekit.core.api.query.match_policy import MatchPolicy
from resolvekit.core.engine.interfaces import PipelineResult
from resolvekit.core.engine.settle import (
    CapabilityEvidence,
    CapabilityHit,
    GetEntity,
    StoredText,
    list_guesses,
    settle,
)
from resolvekit.core.explain.events import EventType, TraceEvent
from resolvekit.core.explain.helpers import emit_pipeline_error, trace_enabled
from resolvekit.core.linking.exact_code import check_deadline
from resolvekit.core.model import (
    EntityRecord,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.model.capability_answers import Answer, Rejection, RowAnswers
from resolvekit.core.model.result import Cause
from resolvekit.core.util.normalization import NormalizationError

if TYPE_CHECKING:
    from resolvekit.capabilities._compiler import BoundCapability
    from resolvekit.core.api.query.codes import CodeLookup
    from resolvekit.core.api.query.prepare import QueryPreparer
    from resolvekit.core.engine import MultiPackRunner
    from resolvekit.core.explain import TraceSink

logger = logging.getLogger(__name__)

_CAPABILITY_REASONS = (
    (ReasonCode.CAPABILITY_MATCH,),
    (ReasonCode.CAPABILITY_SUGGESTION,),
)

_UNSEARCHED = ResolutionResult(
    status=ResolutionStatus.NO_MATCH, reasons=(ReasonCode.NO_CANDIDATES,)
)

# A prepared text with its row filters. The text is the query's ``raw_text``, and
# the filters are the query's domains and the context.
type Row = tuple[Query, ResolutionContext]

type MethodName = Literal["match", "search"]

# What a method said about one question. An empty tuple is no opinion.
type Reply = tuple[Match | Candidate, ...] | Reject | Fail

# A question about a row, with the answers that it has so far.
type _Asked = tuple[Question, RowAnswers]


def question_key(question: Question) -> Hashable:
    """Return what makes a question distinct: every field of it."""
    return (
        question.text,
        question.context._cache_key(),
        question.domains,
        question.from_system,
    )


@dataclass(frozen=True, slots=True)
class BoundMethod:
    """One method of an open capability.

    Attributes:
        declared: The capability in the selection, whose attributes apply.
        kind: Which method it is.
        ask: Returns a reply for each question, in order. It raises when the call
            as a whole failed or its answer has the wrong form.
    """

    declared: BoundCapability
    kind: MethodName
    ask: Callable[[Sequence[Question]], list[Reply]]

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
    questions: Sequence[Question],
) -> list[Reply]:
    """Call the ``_bulk`` form of a method, and check what it returns.

    An invalid answer fails its own question. The log says why, without the texts.

    Raises:
        TypeError: If the method does not return a dictionary.
        ValueError: If a key of the dictionary is not one of *questions*.
    """
    answered = method(questions)
    if not isinstance(answered, Mapping):
        raise TypeError(
            f"{kind}_bulk() must return a dictionary from questions to answers, "
            f"got {type(answered).__name__}"
        )
    if strangers := answered.keys() - set(questions):
        raise ValueError(
            f"{len(strangers)} keys of the reply of {kind}_bulk() are not questions"
        )
    replies = [_checked(kind, answered.get(q)) for q in questions]
    if raised := [reply for reply in replies if isinstance(reply, Raised)]:
        logger.warning(
            "Capability %r failed on %d of %d texts",
            name,
            len(raised),
            len(questions),
            exc_info=_explained(raised[0].error),
        )
        # Drop the errors, which hold on to the frames of the author's code.
        replies = [Fail(r.reason) if isinstance(r, Raised) else r for r in replies]
    for fault in sorted({r.reason for r in replies if isinstance(r, _Invalid)}):
        logger.warning("Capability %r gave an invalid answer: %s", name, fault)
    return replies


class _Invalid(Fail):
    """An answer that the author did not mean as a failure."""


def _checked(kind: MethodName, answer: object) -> Reply:  # noqa: PLR0911 - one return for each kind of answer
    """Return the engine's form of one answer."""
    if answer is None:
        return ()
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


def _invalid(kind: MethodName, answer: object, expected: str) -> _Invalid:
    given = type(answer).__name__
    if isinstance(answer, type):
        given = f"the class {answer.__name__}"
    return _Invalid(f"{kind}() returned {given}; return {expected}")


def _explained(error: Exception) -> Exception:
    if isinstance(error, AttributeError) and isinstance(error.obj, Question):
        error.add_note(
            "The method receives a Question. Read the text from question.text."
        )
    return error


def _call(method: BoundMethod, questions: list[Question]) -> list[Reply]:
    """Ask once. If the call raises, log why and fail every question."""
    try:
        return method.ask(questions)
    except Exception as error:  # The method is the user's code, so any is possible.
        logger.warning("Capability %r failed", method.name, exc_info=_explained(error))
        batch = "" if len(questions) == 1 else f" in a batch of {len(questions)}"
        return [Fail(f"{type(error).__name__}{batch}")] * len(questions)


class CapabilityCall:
    """The questions that one public call sends to the capabilities.

    Each method sees a question once, however many rows or documents raise it and
    however often ``ask`` is called. A failed question is not sent again either.

    Args:
        methods: What to ask.
        is_blocked: Whether a text is blocklisted. As for a code given with its system,
            only the overriding methods are asked about it.
    """

    def __init__(
        self, methods: Sequence[BoundMethod], *, is_blocked: Callable[[str], bool]
    ) -> None:
        # An overriding answer leaves nothing to ask the others.
        self._methods = sorted(methods, key=lambda method: not method.overrides)
        self._is_blocked = is_blocked
        self._replies: dict[tuple[str, str], dict[Hashable, Reply]] = {}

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

        Raises:
            TimeoutError: If a call has to start after *deadline*.
        """
        asked = self._ask("match" if exact else "search", questions, deadline)
        for answers in asked:
            yield replace(answers, exact=exact and answers.answered)

    def _ask(
        self, kind: MethodName, questions: Sequence[Question], deadline: float | None
    ) -> Iterator[RowAnswers]:
        asked: Iterator[_Asked] = ((question, RowAnswers()) for question in questions)
        for method in self._methods:
            if method.kind == kind:
                asked = self._add_answers(method, asked, deadline)
        for _, answers in asked:
            yield answers

    def _add_answers(
        self, method: BoundMethod, questions: Iterator[_Asked], deadline: float | None
    ) -> Iterator[_Asked]:
        """Add the answers of one method to the questions, a batch at a time."""
        replies = self._replies.setdefault((method.name, method.kind), {})
        # A row has no key when the method is not asked about it.
        waiting: list[tuple[_Asked, Hashable | None]] = []
        batch: dict[Hashable, Question] = {}

        def answered() -> Iterator[_Asked]:
            if batch:
                check_deadline(deadline)
                reply = _call(method, list(batch.values()))
                replies.update(zip(batch, reply, strict=True))
                batch.clear()
            for (question, known), key in waiting:
                if key is None:
                    yield question, known
                else:
                    yield question, _with_reply(known, method, replies[key])
            waiting.clear()

        for question, known in questions:
            key = None
            domains = question.domains & method.declared.domains
            if method.overrides:
                pass
            elif self.asks_only_overriding(question):
                domains = frozenset()
            else:
                domains -= question.domains if known.overriding else known.overruled
            if known.failed is None and domains:
                scoped = replace(question, domains=domains)
                key = question_key(scoped)
                if key not in replies:
                    batch[key] = scoped
            waiting.append(((question, known), key))
            if not batch or len(batch) == method.declared.capability.batch_size:
                yield from answered()
        yield from answered()


def _with_reply(known: RowAnswers, method: BoundMethod, reply: Reply) -> RowAnswers:
    """Add what one method said about a row to its answers."""
    domains = method.declared.domains
    if isinstance(reply, Fail):
        return replace(known, failed=method.name, failure=reply.reason)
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


class CapabilityStep:
    """The custom capabilities of one resolver.

    Args:
        methods: Returns the methods of the open capabilities, in the order of the
            selection.
        runner: Looks up names, IDs and row filters.
        code_lookup: Looks up codes.
        query_preparer: Normalizes the names that capabilities return.
        prefer_group: The built-in preference for groups between tied names.
        is_blocked: Whether a text is blocklisted.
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
        overrides: bool,
    ) -> None:
        self.overrides = overrides
        self._methods = methods
        self._is_blocked = is_blocked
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

    def prepare(self) -> None:
        """Open the capabilities if this process has not, and raise their errors."""
        self._methods()

    @property
    def trace_sink(self) -> TraceSink:
        """The sink that the built-in matching reports to by default."""
        return self._runner.trace_sink

    def start(self) -> CapabilityCall:
        """Return the questions of one public call, which start empty."""
        return CapabilityCall(self.methods, is_blocked=self._is_blocked)

    def ask(
        self,
        rows: Sequence[Row],
        *,
        from_system: str | None = None,
        suggestions: bool = True,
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
        *call* continues earlier questions, whose replies are used again. Without
        *suggestions*, search() is not asked.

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

        def question_about(index: int, domains: frozenset[str]) -> Question:
            query, context = rows[index]
            return Question(query.raw_text, context, domains, from_system)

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
        if suggestions and self.suggests:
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
            UnknownCodeSystemError: If an answer uses a code system that no loaded
                domain has.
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
        unknown = filtered = False
        for answer in answers.answers:
            # An overriding rejection leaves nothing to say about its domains.
            overruled = frozenset() if answer.overrides else answers.overruled
            domains = answer.domains - overruled
            found = self._find(
                answer.named,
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
                    answer.named,
                    context=ResolutionContext(),
                    prefer=prefer,
                    deadline=deadline,
                )
                if found or anywhere(domains):
                    filtered = True
                elif not anywhere(overruled):
                    unknown = True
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
                filtered=filtered,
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
        named: Match | Candidate,
        packs: frozenset[str],
        context: ResolutionContext,
        *,
        prefer: Callable[[ResolutionResult], ResolutionResult],
        deadline: float | None,
    ) -> list[tuple[str, str]]:
        """Look one entity up in *packs*, by the built-in exact rules."""
        check_deadline(deadline)
        if named.code is not None:
            system, value = named.code
            self._code_lookup.validate_system(system)
            found, _ = self._code_lookup._matches(
                system, value, context, domains=packs, deadline=deadline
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
