"""What the custom matchers said about one row, kept with its result."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from resolvekit.capabilities._declarations import Candidate, Match

if TYPE_CHECKING:
    from resolvekit.core.model.query import ResolutionContext
    from resolvekit.core.model.result import Cause


@dataclass(frozen=True, slots=True)
class Answer:
    """One entity that a capability named, before it is looked up in the loaded data.

    Attributes:
        matcher: The name of the capability.
        domains: The domains in which the entity is looked up.
        named: What the capability returned.
        accepted: Whether the entity can become the result. A match always can.
        score: The score of a candidate, or None for a match.
        overrides: Whether the match wins over stored names.
    """

    matcher: str
    domains: frozenset[str]
    named: Match | Candidate
    accepted: bool = True
    score: float | None = None
    overrides: bool = False

    @property
    def reference(self) -> tuple[str, str]:
        """How the answer names its entity, and the ID, code or name it gives."""
        named = self.named
        if named.code is not None:
            return f"code.{named.code[0]}", named.code[1]
        return ("id", named.id) if named.id is not None else ("name", named.name or "")


@dataclass(frozen=True, slots=True)
class Rejection:
    """The reply of one exact matcher that the text names no entity.

    Attributes:
        matcher: The name of the matcher.
        domains: The domains in which the rejection counts.
        reason: What the author of the matcher said about it.
        overrides: Whether it wins over the answers of ordinary capabilities.
    """

    matcher: str
    domains: frozenset[str]
    reason: str = ""
    overrides: bool = False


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

    The matches come from exact matchers or from inexact ones, because an exact one
    leaves nothing to ask an inexact matcher. Rejections come from exact matchers,
    and can stand beside suggestions for the other domains.

    Attributes:
        exact: Whether an exact matcher spoke, and no inexact one gave a match.
        answers: The matches, in the order of the matchers.
        rejections: The rejections, in the order of the matchers.
        failed: The name of the matcher that failed, or None.
        failure: What went wrong, for a failed matcher.
        unreadable: Why the loaded data could not be read for this row, so that
            nobody knows which matchers to ask, or None.
        mention: The scope of the call for a mention in a document, or None when
            the row is a whole value.
        preferred: Entity types that settle a tie between the owners of a name, each
            with the domain it applies to, or None for every domain. An explanation
            replays the answers with the preference of the call.
    """

    exact: bool = False
    answers: tuple[Answer, ...] = ()
    rejections: tuple[Rejection, ...] = ()
    failed: str | None = None
    failure: str = ""
    unreadable: Cause | None = None
    mention: MentionScope | None = None
    preferred: frozenset[tuple[str | None, str]] = frozenset()

    @property
    def decide_nothing(self) -> bool:
        """Whether the built-in decision stands as it is."""
        return not self.answered and self.failed is None and self.unreadable is None

    @property
    def answered(self) -> bool:
        """Whether a matcher named an entity or rejected the text."""
        return bool(self.answers or self.rejections)

    @property
    def rejected_domains(self) -> frozenset[str]:
        """The domains in which the text names no entity, by a matcher's answer."""
        return frozenset().union(*(reply.domains for reply in self.rejections))

    @property
    def overriding(self) -> bool:
        """Whether a match wins over stored names, so that nothing else counts."""
        return any(answer.overrides for answer in self.answers)

    @property
    def overruled(self) -> frozenset[str]:
        """The domains in which a rejection wins over everything but its equals."""
        return frozenset().union(*(r.domains for r in self.rejections if r.overrides))

    def open_domains(self, domains: frozenset[str]) -> frozenset[str]:
        """Return the *domains* in which no matcher rejects the text."""
        return domains - self.rejected_domains

    def after_rejections(self, earlier: RowAnswers | None) -> RowAnswers:
        """Return these answers of inexact matchers with the *earlier* rejections."""
        if earlier is None or not earlier.rejections:
            return self
        return replace(self, rejections=earlier.rejections, exact=not self.answers)

    def describe(self) -> list[str]:
        """Return each reply as text, or the failure, with the matcher's name."""
        if self.failed is not None:
            return [_said(f"{self.failed}: failed", self.failure)]
        lines = []
        for answer in self.answers:
            field, value = answer.reference
            suffix = "" if answer.score is None else f" ({answer.score:.2f})"
            lines.append(f"{answer.matcher}: {field} {value!r}{suffix}")
        lines += [
            _said(f"{reply.matcher}: rejected", reply.reason)
            for reply in self.rejections
        ]
        return lines

    @property
    def rejection_reasons(self) -> tuple[str, ...]:
        """The reasons that came with the rejections, in the order of asking."""
        return tuple(reply.reason for reply in self.rejections if reply.reason)


def _said(what: str, why: str) -> str:
    return f"{what} ({why})" if why else what
