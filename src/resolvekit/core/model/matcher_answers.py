"""What the custom matchers said about one row, kept with its result."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from resolvekit.capabilities._declarations import Match

if TYPE_CHECKING:
    from resolvekit.core.model.query import ResolutionContext


@dataclass(frozen=True, slots=True)
class Answer:
    """One match from one matcher, before it is looked up in the loaded data.

    Attributes:
        matcher: The name of the matcher.
        domains: The domains in which the match is looked up.
        accept_from: The matcher's threshold, or None for an exact matcher.
        match: What the function returned.
    """

    matcher: str
    domains: frozenset[str]
    accept_from: float | None
    match: Match

    @property
    def reference(self) -> tuple[str, str]:
        """How the match names its entity, and the ID, code or name it gives."""
        match = self.match
        if match.code is not None:
            return f"code.{match.code[0]}", match.code[1]
        return ("id", match.id) if match.id is not None else ("name", match.name or "")


@dataclass(frozen=True, slots=True)
class MentionScope:
    """What the caller of ``parse()`` allows a mention to mean.

    Detection narrows a mention to one domain and the types of its stored name.
    An answer beyond that, but inside this scope, contradicts the detection.

    Attributes:
        domains: The domains that the call reads.
        context: The filters of the call.
    """

    domains: frozenset[str]
    context: ResolutionContext


@dataclass(frozen=True, slots=True)
class RowAnswers:
    """The answers that apply to one row.

    They come from exact matchers or from inexact ones, because an exact answer
    leaves nothing to ask an inexact matcher.

    Attributes:
        exact: Whether an exact matcher answered.
        answers: The matches, in the order of the matchers.
        failed: The name of the matcher that failed, or None.
        unreadable: Whether the loaded data could not be read for this row, so
            that nobody knows which matchers to ask.
        mention: The scope of the call for a mention in a document, or None when
            the row is a whole value.
        preferred: Entity types that settle a tie between the owners of a name, each
            with the domain it applies to, or None for every domain. An explanation
            replays the answers with the preference of the call.
        compare: Whether capabilities still have to check the candidates.
    """

    exact: bool = False
    answers: tuple[Answer, ...] = ()
    failed: str | None = None
    unreadable: bool = False
    mention: MentionScope | None = None
    preferred: frozenset[tuple[str | None, str]] = frozenset()
    compare: bool = False

    @property
    def decide_nothing(self) -> bool:
        """Whether the built-in decision stands as it is."""
        return not (
            self.answers or self.compare or self.failed is not None or self.unreadable
        )

    def describe(self) -> list[str]:
        """Return each answer as text, or the failure, with the matcher's name."""
        if self.failed is not None:
            return [f"{self.failed}: failed"]
        lines = []
        for answer in self.answers:
            field, value = answer.reference
            score = answer.match.score
            suffix = "" if score is None else f" ({score:.2f})"
            lines.append(f"{answer.matcher}: {field} {value!r}{suffix}")
        return lines
