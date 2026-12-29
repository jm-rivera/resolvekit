"""Ask the custom matchers about the mentions that parse() found."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from resolvekit.capabilities import Question
from resolvekit.core.model import ResolutionContext, ResolutionResult
from resolvekit.core.model.matcher_answers import RowAnswers

if TYPE_CHECKING:
    from resolvekit.core.api.query.matchers import MatcherCall
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.model.matcher_answers import MentionScope


class ResolverMentionMatchers:
    """The matchers of one ``parse()`` or ``parse_bulk()`` call.

    Args:
        resolver: Links each mention.
        call: The questions sent so far, and the matchers to ask.
        deadline: Monotonic time at which the call runs out of time.
    """

    def __init__(
        self,
        resolver: Resolver,
        call: MatcherCall,
        *,
        deadline: float | None,
    ) -> None:
        self._resolver = resolver
        self._call = call
        self._deadline = deadline

    def ask(
        self, mentions: Sequence[tuple[str, MentionScope]], *, exact: bool
    ) -> Iterator[RowAnswers]:
        """Ask the exact or the inexact matchers about *mentions*, in batches.

        Raises:
            TimeoutError: If a call has to start after the deadline.
        """
        limit = self._resolver._max_query_length
        questions = [
            Question(text[:limit], scope.context, scope.domains)
            for text, scope in mentions
        ]
        replies = self._call.ask(questions, exact=exact, deadline=self._deadline)
        for (_, scope), answers in zip(mentions, replies, strict=True):
            yield replace(answers, mention=scope)

    @property
    def reranks(self) -> bool:
        step = self._resolver._resolve_flow.matchers
        return step is not None and step.reranks

    def rank(
        self, mentions: Sequence[tuple[str, MentionScope, ResolutionResult]]
    ) -> Iterator[RowAnswers]:
        """Ask rerank() about the candidates of each mention, in batches."""
        limit = self._resolver._max_query_length
        questions = [
            Question(text[:limit], scope.context, scope.domains, result.candidates)
            for text, scope, result in mentions
        ]
        for reply in self._call.rank(questions, deadline=self._deadline):
            yield (reply if reply.failed is not None else RowAnswers(ranking=reply))

    def match(self, text: str, *, context: ResolutionContext) -> ResolutionResult:
        """Return the built-in match, without asking the matchers."""
        return self._resolver._resolve_one(
            text,
            context=context,
            deadline=self._deadline,
            matcher_answers=RowAnswers(),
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
            matcher_answers=answers,
            built=built._raw_decision or built,
        )
