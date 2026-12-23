"""Ask the custom matchers about the mentions that parse() found."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from resolvekit.core.model import ResolutionContext, ResolutionResult
from resolvekit.core.model.matcher_answers import MentionScope, RowAnswers

if TYPE_CHECKING:
    from resolvekit.core.api.query.matchers import MatcherCall
    from resolvekit.core.api.resolver import Resolver


class ResolverMentionMatchers:
    """The matchers of one ``parse()`` or ``parse_bulk()`` call.

    Args:
        resolver: Links each mention.
        call: The questions sent so far, and the matchers to ask.
        scope: What the call allows a mention to mean.
        deadline: Monotonic time at which the call runs out of time.
    """

    def __init__(
        self,
        resolver: Resolver,
        call: MatcherCall,
        *,
        scope: MentionScope,
        deadline: float | None,
    ) -> None:
        self._resolver = resolver
        self._call = call
        self._scope = scope
        self._deadline = deadline

    def questions(self, texts: Sequence[str]) -> list[tuple[str, frozenset[str]]]:
        """Return each text as it is sent, with the domains it may match."""
        limit = self._resolver._max_query_length
        return [(text[:limit], self._scope.domains) for text in texts]

    def ask(self, texts: Sequence[str], *, exact: bool) -> list[RowAnswers]:
        """Ask the exact or the inexact matchers about *texts*.

        Raises:
            TimeoutError: If the call runs out of time.
        """
        answers = self._call.ask(
            self.questions(texts), exact=exact, deadline=self._deadline
        )
        return [replace(answer, mention=self._scope) for answer in answers]

    def link(
        self,
        text: str,
        *,
        context: ResolutionContext,
        answers: RowAnswers,
        built: ResolutionResult | None = None,
    ) -> ResolutionResult:
        """Combine *answers* with the built-in match, or with *built* if given."""
        return self._resolver._resolve_one(
            text,
            context=context,
            deadline=self._deadline,
            matcher_answers=answers,
            built=None if built is None else built._raw_decision or built,
        )
