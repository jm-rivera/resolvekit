"""What the custom capabilities said about one row, kept with its result."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from resolvekit._core.model.result import Cause
from resolvekit.capabilities._declarations import Candidate, Fail, Match, Raised

if TYPE_CHECKING:
    from resolvekit._core.model.query import ResolutionContext
    from resolvekit._core.model.result import CandidateSummary, ResolutionResult


def cause_of(reply: Fail) -> Cause | None:
    """Return the exception behind a failure, or None if the author returned it."""
    return Cause(reply.error) if isinstance(reply, Raised) else None


@dataclass(frozen=True, slots=True)
class Answer:
    """One entity that a capability named, before it is looked up in the loaded data.

    Attributes:
        capability: The name of the capability.
        domains: The domains in which the entity is looked up.
        named: What the capability returned.
        accepted: Whether the entity can become the result. A match always can.
        score: The score of a candidate, or None for a match.
        overrides: Whether the match wins over stored names.
    """

    capability: str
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
    """The answer of one match() method that the text names no entity.

    Attributes:
        capability: The name of the capability.
        domains: The domains in which the rejection counts.
        reason: What the author of the capability said about it.
        overrides: Whether it wins over the answers of ordinary capabilities.
    """

    capability: str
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
class Reranking:
    """What the rerankers made of the candidates of one row.

    Attributes:
        said: What each reranker answered, in the order of asking.
        answered_by: The rerankers that had an opinion.
        candidates: The first candidates of the new order, as many as a result
            lists. None if the rerankers left the order as it was.
        is_cut: Whether more candidates are left than *candidates* has.
        taken_out: The IDs of the candidates that they took out.
        best_guess: What matching ranks first, if the first candidate of the new
            order is a guess. Scores do not choose between guesses.
        chosen: The candidate that replaces the decision, or None.
        chosen_by: The reranker that chose it.
        rejected_by: The reranker that withdrew the decision, or None.
        reason: Why, in the words of its author.
    """

    said: tuple[tuple[str, str], ...] = ()
    answered_by: tuple[str, ...] = ()
    candidates: tuple[CandidateSummary, ...] | None = None
    is_cut: bool = False
    taken_out: frozenset[str] = frozenset()
    best_guess: CandidateSummary | None = None
    chosen: CandidateSummary | None = None
    chosen_by: str = ""
    rejected_by: str | None = None
    reason: str = ""

    @property
    def changes(self) -> bool:
        """Whether the result differs from what it was before."""
        return (
            self.candidates is not None
            or self.chosen is not None
            or self.rejected_by is not None
        )


@dataclass(frozen=True, slots=True)
class RowAnswers:
    """The answers that apply to one row.

    The answers come from match() or from search(), because a match() leaves nothing to
    search for. Rejections come from match(), and can stand beside the candidates of
    search() for the other domains.

    Attributes:
        exact: Whether a match() spoke, and no search() gave a candidate.
        answers: The entities named, in the order of the capabilities.
        rejections: The rejections, in the order of the capabilities.
        notes: Why a capability that could answer did not.
        failed: The name of the capability that failed, or None.
        failure: What went wrong, for a failed capability.
        cause: The exception that the failed capability raised, if it did.
        set_aside: The failure of a capability in a domain that the call searches only
            for the entities of another domain. It fails the row unless another domain
            resolves the text.
        unreadable: Why the loaded data could not be read for this row, so that
            nobody knows which capabilities to ask, or None.
        mention: The scope of the call for a mention in a document, or None when
            the row is a whole value.
        preferred: Entity types that settle a tie between the owners of a name, each
            with the domain it applies to, or None for every domain. An explanation
            replays the answers with the preference of the call.
        reranking: What the rerankers did, or None if they were not asked.
        settled: The decision that the rerankers were asked about, so that a row of
            a batch is not matched twice. A result does not keep it.
    """

    exact: bool = False
    answers: tuple[Answer, ...] = ()
    rejections: tuple[Rejection, ...] = ()
    notes: tuple[str, ...] = ()
    failed: str | None = None
    failure: str = ""
    cause: Cause | None = None
    set_aside: RowAnswers | None = None
    unreadable: Cause | None = None
    mention: MentionScope | None = None
    preferred: frozenset[tuple[str | None, str]] = frozenset()
    reranking: Reranking | None = None
    settled: ResolutionResult | None = None

    @property
    def decide_nothing(self) -> bool:
        """Whether the built-in decision stands as it is."""
        return (
            not self.answered
            and self.failed is None
            and self.set_aside is None
            and self.unreadable is None
            and not (self.reranking is not None and self.reranking.changes)
        )

    @property
    def answered(self) -> bool:
        """Whether a capability named an entity or rejected the text."""
        return bool(self.answers or self.rejections)

    @property
    def rejected_domains(self) -> frozenset[str]:
        """The domains in which the text names no entity, by a capability's answer."""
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
        """Return the *domains* in which no capability rejects the text."""
        return domains - self.rejected_domains

    def after_rejections(self, earlier: RowAnswers | None) -> RowAnswers:
        """Return these answers of search() with what match() left of *earlier*."""
        if earlier is None:
            return self
        both = replace(
            self,
            notes=(*earlier.notes, *self.notes),
            set_aside=earlier.set_aside or self.set_aside,
        )
        if not earlier.rejections:
            return both
        return replace(both, rejections=earlier.rejections, exact=not self.answers)

    def with_failure(self) -> RowAnswers:
        """Return these answers as those of a row that failed."""
        failure = self.set_aside
        if failure is None:
            return self
        return replace(
            self,
            failed=failure.failed,
            failure=failure.failure,
            cause=failure.cause,
            set_aside=None,
        )

    def describe(self) -> list[str]:
        """Return each reply as text, or the failure, with the capability's name."""
        if self.failed is not None:
            return [_said(f"{self.failed}: failed", self.failure)]
        lines = []
        for answer in self.answers:
            field, value = answer.reference
            suffix = "" if answer.score is None else f" ({answer.score:.2f})"
            line = f"{answer.capability}: {field} {value!r}{suffix}"
            reason = answer.named.reason if isinstance(answer.named, Match) else ""
            lines.append(_said(line, reason))
        lines += [
            _said(f"{reply.capability}: rejected", reply.reason)
            for reply in self.rejections
        ]
        lines += self.notes
        if self.set_aside is not None:
            lines += self.set_aside.describe()
        if self.reranking is not None:
            lines += [f"{name}: {what}" for name, what in self.reranking.said]
        return lines

    @property
    def rejection_reasons(self) -> tuple[str, ...]:
        """The reasons that came with the rejections, in the order of asking."""
        reasons = [reply.reason for reply in self.rejections]
        if self.reranking is not None:
            reasons.append(self.reranking.reason)
        return tuple(filter(None, reasons))


def _said(what: str, why: str) -> str:
    return f"{what} ({why})" if why else what
