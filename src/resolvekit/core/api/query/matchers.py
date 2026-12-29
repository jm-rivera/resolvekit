"""Ask the custom matchers, and look their answers up in the loaded data.

The engine never calls a user's function. ``ask`` runs before matching and takes
any number of rows. ``settle`` then combines the answers of one row with its
built-in result.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING

from resolvekit.capabilities import Match, Matcher
from resolvekit.core.api.query.match_policy import MatchPolicy
from resolvekit.core.engine.settle import (
    GetEntity,
    MatcherEvidence,
    MatcherHit,
    StoredText,
    apply_support,
    settle,
)
from resolvekit.core.engine.tier_utils import EXACT_TIERS
from resolvekit.core.explain.events import EventType, TraceEvent
from resolvekit.core.explain.helpers import emit_pipeline_error, trace_enabled
from resolvekit.core.linking.exact_code import check_deadline
from resolvekit.core.model import (
    EntityRecord,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
)
from resolvekit.core.model.matcher_answers import Answer, RowAnswers
from resolvekit.core.util.normalization import NormalizationError

if TYPE_CHECKING:
    from resolvekit.capabilities._compiler import BoundMatcher
    from resolvekit.core.api.query.codes import CodeLookup
    from resolvekit.core.api.query.prepare import QueryPreparer
    from resolvekit.core.engine import MultiPackRunner, PipelineResult
    from resolvekit.core.explain import TraceSink

logger = logging.getLogger(__name__)

_MATCHER_REASONS = ((ReasonCode.MATCHER_EXACT,), (ReasonCode.MATCHER_SUGGESTION,))

# A prepared text with its row filters. The text is the query's ``raw_text``, and
# the filters are the query's domains and the context.
type Row = tuple[Query, ResolutionContext]

# A text, the domains it may match, and the answers that it has so far.
type _Question = tuple[str, frozenset[str], RowAnswers]


@dataclass(frozen=True, slots=True)
class Check:
    """The ``compare`` method of a capability with its index bound."""

    compare: Callable[[str, Sequence[EntityRecord]], Sequence[int]]
    domains: frozenset[str]


class MatcherCall:
    """The questions that one public call sends to its matchers.

    Each function sees a text once, however many rows or documents hold it and
    however often ``ask`` is called. A failed text is not sent again either.
    """

    def __init__(
        self, exact: Sequence[BoundMatcher], inexact: Sequence[BoundMatcher]
    ) -> None:
        self._exact = exact
        self._inexact = inexact
        self._replies: dict[str, dict[str, tuple[Match, ...] | None]] = {}

    @property
    def answered_by(self) -> tuple[str, ...]:
        """The matchers that returned a match or failed, in the order of asking."""
        return tuple(
            name
            for name, replies in self._replies.items()
            if any(reply is None or reply for reply in replies.values())
        )

    def ask(
        self,
        questions: Sequence[tuple[str, frozenset[str]]],
        *,
        exact: bool,
        deadline: float | None = None,
    ) -> Iterator[RowAnswers]:
        """Ask the exact or the inexact matchers, and yield the answers in order.

        A batch is sent when the caller needs an answer from it, so the answers
        that arrive before *deadline* can be used before it.

        Args:
            questions: Each text with the domains it may match. A matcher whose
                answers count in none of them is not asked.
            exact: Which kind of matcher to ask.
            deadline: Checked before each call. A running function is not stopped.

        Raises:
            TimeoutError: If a call has to start after *deadline*.
        """
        asked: Iterator[_Question] = (
            (text, domains, RowAnswers()) for text, domains in questions
        )
        for bound in self._exact if exact else self._inexact:
            asked = self._add_answers(bound, asked, deadline)
        for _, _, answers in asked:
            yield replace(answers, exact=exact and bool(answers.answers))

    def _add_answers(
        self,
        bound: BoundMatcher,
        questions: Iterator[_Question],
        deadline: float | None,
    ) -> Iterator[_Question]:
        """Add the answers of one matcher to the questions, a batch at a time."""
        matcher = bound.matcher
        replies = self._replies.setdefault(matcher.name, {})
        waiting: list[tuple[_Question, bool]] = []
        batch: dict[str, None] = {}

        def answered() -> Iterator[_Question]:
            if batch:
                check_deadline(deadline)
                reply = _call(matcher, tuple(batch))
                for text in batch:
                    replies[text] = None if reply is None else reply[text]
                batch.clear()
            for (text, domains, known), concerned in waiting:
                matches = replies[text] if concerned else ()
                new = tuple(
                    Answer(matcher.name, bound.domains, matcher.accept_from, match)
                    for match in matches or ()
                )
                failed = matcher.name if matches is None else known.failed
                yield (
                    text,
                    domains,
                    replace(known, answers=known.answers + new, failed=failed),
                )
            waiting.clear()

        for question in questions:
            text, domains, answers = question
            concerned = answers.failed is None and bool(domains & bound.domains)
            waiting.append((question, concerned))
            if concerned and text not in replies:
                batch[text] = None
            if not batch or len(batch) == matcher.batch_size:
                yield from answered()
        yield from answered()


class MatcherStep:
    """The custom matchers of one resolver.

    Args:
        matchers: The matchers, in the order of the selection.
        runner: Looks up names, IDs and row filters.
        code_lookup: Looks up codes.
        query_preparer: Normalizes the names that matchers return.
        prefer_group: The built-in preference for groups between tied names.
        checks: The capabilities that compare candidates with the text.
    """

    def __init__(
        self,
        matchers: Sequence[BoundMatcher],
        *,
        runner: MultiPackRunner,
        code_lookup: CodeLookup,
        query_preparer: QueryPreparer,
        prefer_group: Callable[[ResolutionResult], ResolutionResult],
        checks: Sequence[Check] = (),
    ) -> None:
        self._checks = checks
        self._exact = [m for m in matchers if m.matcher.evidence == "exact"]
        self._inexact = [m for m in matchers if m.matcher.evidence == "inexact"]
        self._runner = runner
        self._code_lookup = code_lookup
        self._query_preparer = query_preparer
        self._prefer_group = prefer_group

    @property
    def suggests(self) -> bool:
        """Whether anything but an exact matcher can change a result."""
        return bool(self._inexact or self._checks)

    @property
    def trace_sink(self) -> TraceSink:
        """The sink that the built-in matching reports to by default."""
        return self._runner.trace_sink

    def start(self) -> MatcherCall:
        """Return the questions of one public call, which start empty."""
        return MatcherCall(self._exact, self._inexact)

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

        Exact matchers are asked about every distinct text. Inexact ones are asked
        about a text when a row with it has no stored owner and no exact answer.
        A text that several rows share is sent once. A row whose stored data
        cannot be read is reported as unreadable and does not stop the others.
        *call* continues earlier questions, whose replies are used again. Without
        *suggestions*, no inexact matcher is asked.

        Raises:
            TimeoutError: If *deadline* passes.
        """
        scopes: dict[int, frozenset[str]] = {}
        stored: dict[int, bool] = {}
        unreadable: set[int] = set()

        def read[T](into: dict[int, T], index: int, lookup: Callable[[], T]) -> None:
            try:
                into[index] = lookup()
            except TimeoutError:
                raise
            except Exception as error:
                # A failing store is an error result for its row, as in the runner.
                emit_pipeline_error(trace or self.trace_sink, error)
                unreadable.add(index)

        for index, row in enumerate(rows):
            read(scopes, index, partial(self._runner.packs_in_scope, *row))

        call = call or self.start()
        answers = dict.fromkeys(range(len(rows)), RowAnswers(unreadable=True))

        def put(pending: list[int], *, exact: bool) -> None:
            questions = [(rows[i][0].raw_text, scopes[i]) for i in pending]
            replies = list(call.ask(questions, exact=exact, deadline=deadline))
            check_deadline(deadline)
            answers.update(zip(pending, replies, strict=True))

        put(list(scopes), exact=True)
        if self._inexact and suggestions:
            for index in scopes:
                if not answers[index].answers and answers[index].failed is None:
                    read(stored, index, partial(self._is_stored, rows[index], deadline))
            put([index for index, found in stored.items() if not found], exact=False)
        for index in unreadable:
            answers[index] = RowAnswers(unreadable=True)
        if self._checks:
            return [
                replace(answer, compare=not answer.exact) for answer in answers.values()
            ]
        return list(answers.values())

    def _support(
        self, text: str, found: Iterable[tuple[str | None, str]], read: GetEntity
    ) -> dict[str, int]:
        """Add up what the checks say about each candidate. A contradiction wins."""
        known = {eid: (pack, read(pack, eid)) for pack, eid in found}
        said: dict[str, list[int]] = {eid: [0] for eid in known}
        for check in self._checks:
            concerned = {
                eid: entity
                for eid, (pack, entity) in known.items()
                if entity is not None and pack in check.domains
            }
            if not concerned:
                continue
            reply = check.compare(text, list(concerned.values()))
            for eid, number in zip(concerned, reply, strict=True):
                said[eid].append(number)
        return {
            eid: min(numbers) if min(numbers) < 0 else sum(numbers)
            for eid, numbers in said.items()
        }

    def _is_stored(self, row: Row, deadline: float | None) -> bool:
        stored = self._runner.stored_text(*row, deadline=deadline)
        check_deadline(deadline)
        return bool(stored.owners) or stored.hidden_code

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
        if not answers.answers and not answers.compare:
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
        result = built.result
        # A name or code that equals the text is not judged by its parts.
        is_exact = (
            result.match_tier in EXACT_TIERS and not result.is_spelling_correction
        )
        if answers.compare and not is_exact:
            found: dict[str, str | None] = {hit.entity_id: hit.pack_id for hit in hits}
            found |= {c.entity_id: c.pack_id for c in result.candidates}
            support = self._support(
                query.raw_text, ((pack, eid) for eid, pack in found.items()), read
            )
            hits = [replace(hit, support=support[hit.entity_id]) for hit in hits]
            built.result = apply_support(result, support)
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
            ),
            get_entity=read,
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
        outside=outside,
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
        },
    )


def _call(
    matcher: Matcher, texts: Sequence[str]
) -> dict[str, tuple[Match, ...]] | None:
    """Call the function once, or return None and log why it failed."""
    try:
        return _checked(matcher, texts, matcher.function(list(texts)))
    except Exception:  # The function is the user's code, so any error is possible.
        logger.warning("Matcher %r failed", matcher.name, exc_info=True)
        return None


def _checked(
    matcher: Matcher, texts: Sequence[str], reply: object
) -> dict[str, tuple[Match, ...]]:
    """Copy a function's reply, or raise if it breaks the contract.

    The errors go to the log, so they count the faults and leave out the texts.
    """
    if not isinstance(reply, Mapping):
        raise TypeError(
            "a matcher must return a mapping from text to a list of matches, "
            f"got {type(reply).__name__}"
        )
    if unknown := set(reply) - set(texts):
        raise ValueError(f"the reply has {len(unknown)} texts that were not asked")
    found = {
        text: matches
        for text in texts
        if isinstance(matches := reply.get(text, ()), (list, tuple))
    }
    if wrong := len(texts) - len(found):
        raise TypeError(
            f"the reply for {wrong} of {len(texts)} texts is not a list of Match objects"
        )
    checked = {
        text: tuple(match for match in matches if isinstance(match, Match))
        for text, matches in found.items()
    }
    total = sum(map(len, found.values()))
    if wrong := total - sum(map(len, checked.values())):
        raise TypeError(f"{wrong} of {total} matches are not Match objects")
    scores = [match.score for matches in checked.values() for match in matches]
    if matcher.evidence == "inexact" and (wrong := scores.count(None)):
        raise ValueError(
            f"{wrong} of {total} matches have no score, and an inexact matcher needs one"
        )
    if matcher.evidence == "exact" and (wrong := total - scores.count(None)):
        raise ValueError(
            f"{wrong} of {total} matches have a score, and an exact matcher takes none"
        )
    return checked
