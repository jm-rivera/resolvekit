"""Ask the custom capabilities about the mentions that parse() found."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from resolvekit._core.api.query.capabilities import Settled
from resolvekit._core.engine.interfaces import PipelineResult
from resolvekit._core.model import ResolutionContext, ResolutionResult
from resolvekit._core.model.capability_answers import RowAnswers
from resolvekit.capabilities import Question

if TYPE_CHECKING:
    from resolvekit._core.api.query.capabilities import CapabilityCall
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.model.capability_answers import MentionScope


class ResolverMentionCapabilities:
    """The capabilities of one ``parse()`` or ``parse_bulk()`` call.

    Args:
        resolver: Links each mention.
        call: The questions sent so far, and the capabilities to ask.
        deadline: Monotonic time at which the call runs out of time.
    """

    def __init__(
        self,
        resolver: Resolver,
        call: CapabilityCall,
        *,
        deadline: float | None,
    ) -> None:
        self._resolver = resolver
        self._call = call
        self._deadline = deadline

    @property
    def overrides(self) -> bool:
        """Whether an answer can win over the blocklist."""
        return self._call.overrides

    def ask(
        self, mentions: Sequence[tuple[str, MentionScope]], *, exact: bool
    ) -> Iterator[RowAnswers]:
        """Ask match() or search() about *mentions*, in batches.

        Raises:
            TimeoutError: If a call has to start after the deadline.
        """
        limit = self._resolver._max_query_length
        questions = [
            Question(text[:limit], scope.context, scope.domains)
            for text, scope in mentions
        ]
        replies = self._call.ask(
            questions,
            exact=exact,
            deadline=self._deadline,
            is_blocked=self._resolver._resolve_flow.is_blocked,
        )
        for (_, scope), answers in zip(mentions, replies, strict=True):
            yield replace(answers, mention=scope)

    def rerank(
        self,
        mentions: Sequence[
            tuple[str, ResolutionContext, MentionScope, RowAnswers, ResolutionResult]
        ],
    ) -> Iterator[RowAnswers]:
        """Ask the rerankers about the candidates of each mention, in batches.

        Raises:
            TimeoutError: If a call has to start after the deadline.
        """
        step = self._resolver._resolve_flow.capabilities
        if step is None or not step.reranks(None):
            return iter([answers for *_, answers, _ in mentions])

        def settled() -> Iterator[Settled]:
            for text, context, scope, answers, result in mentions:
                row = self._resolver._query_preparer.prepare_query(text, context, None)
                yield Settled(
                    row,
                    replace(answers, mention=scope),
                    PipelineResult(result=result._raw_decision or result),
                    scope.context,
                    scope.domains,
                )

        return step.rerank(settled(), deadline=self._deadline, call=self._call)

    def match(self, text: str, *, context: ResolutionContext) -> ResolutionResult:
        """Return the built-in match, without asking the capabilities."""
        return self._resolver._resolve_one(
            text,
            context=context,
            deadline=self._deadline,
            capability_answers=RowAnswers(),
        )

    def combine(
        self,
        text: str,
        *,
        context: ResolutionContext,
        answers: RowAnswers,
        built: ResolutionResult,
    ) -> ResolutionResult:
        """Combine *answers* with *built*, the match that the mention has."""
        return self._resolver._resolve_one(
            text,
            context=context,
            deadline=self._deadline,
            capability_answers=answers,
            built=built._raw_decision or built,
        )
