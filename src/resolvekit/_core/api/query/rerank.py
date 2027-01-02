"""Apply what each reranker says to the candidates of one question."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from resolvekit._core.engine.tier_utils import EXACT_TIERS, MAX_RESULT_CANDIDATES
from resolvekit._core.model import CandidateSummary
from resolvekit._core.model.capability_answers import Reranking, cause_of
from resolvekit._core.model.result import Cause
from resolvekit.capabilities import Fail, Match, Question, Reject

# Most scores that an explanation gives for one reranker.
_SCORES_SAID = 10


def match_levels(question: Question) -> dict[str, int]:
    """Return how closely each candidate matches the text, 0 for a name or a code.

    Inexact candidates share one level, because they come from different searches,
    whose scores cannot be compared.
    """
    exact = {candidate.entity_id for candidate in question.exact_matches}
    return {
        c.entity_id: 0 if c.match_tier in EXACT_TIERS or c.entity_id in exact else 1
        for c in question.candidates
    }


@dataclass(slots=True)
class Ranking:
    """The candidates of one question, as the rerankers so far have left them.

    Attributes:
        question: The question, with its candidates in the order that they were
            found.
        levels: How closely each candidate matches the text, by its ID. A score
            moves a candidate only within its level.
        candidates: The candidates in their order now.
        answer: The candidate that is the answer so far, or None.
        chosen_by: The reranker that chose the answer, or "" for matching.
        rejected_by: The reranker that withdrew the answer, or None.
        reason: Why, in the words of its author.
        said: What each reranker answered.
        answered_by: The rerankers that had an opinion.
        failed: The reranker that failed, or None. Later ones are not asked.
        failure: What went wrong.
        cause: The exception that the reranker raised, if it did.
    """

    question: Question
    levels: Mapping[str, int]
    candidates: tuple[CandidateSummary, ...] = field(init=False)
    answer: CandidateSummary | None = field(init=False)
    chosen_by: str = ""
    rejected_by: str | None = None
    reason: str = ""
    said: list[tuple[str, str]] = field(default_factory=list)
    answered_by: list[str] = field(default_factory=list)
    failed: str | None = None
    failure: str = ""
    cause: Cause | None = None

    def __post_init__(self) -> None:
        self.candidates = self.question.candidates
        self.answer = self.question.answer

    def question_for(self, domains: frozenset[str], limit: int) -> Question | None:
        """Return the question for a reranker of *domains*, or None without candidates.

        *limit* does not count or cut the exact matches.
        """
        domains &= self.question.domains
        seen = []
        for candidate in self.candidates:
            if candidate.pack_id not in domains:
                continue
            if self.levels[candidate.entity_id] > 0:
                if limit == 0:
                    continue
                limit -= 1
            seen.append(candidate)
        if not seen:
            return None
        answer = self.answer
        if answer is not None and answer.pack_id not in domains:
            answer = None
        return replace(
            self.question, candidates=tuple(seen), domains=domains, answer=answer
        )

    def apply(
        self,
        name: str,
        question: Question,
        reply: Match | Reject | Fail | Sequence[float | None],
    ) -> None:
        """Apply the *reply* of the reranker *name* to the *question* it received."""
        if reply != ():
            self.answered_by.append(name)
        match reply:
            case Fail():
                self.failed, self.failure = name, reply.reason
                self.cause = cause_of(reply)
            case Match():
                self._choose(name, question, reply)
            case Reject():
                self._reject(name, question, reply)
            case _ if reply:
                self._score(name, question, reply)
            case _:
                self.said.append((name, "no opinion"))

    def _choose(self, name: str, question: Question, reply: Match) -> None:
        self.said.append((name, f"chose {reply.id!r}{_because(reply.reason)}"))
        chosen = next(c for c in question.candidates if c.entity_id == reply.id)
        if self.answer is None or self.answer.entity_id != chosen.entity_id:
            self.answer, self.chosen_by = chosen, name
            self.rejected_by, self.reason = None, ""

    def _reject(self, name: str, question: Question, reply: Reject) -> None:
        said = f"rejected the candidates{_because(reply.reason)}"
        self.said.append((name, said))
        others = tuple(c for c in self.candidates if c.pack_id not in question.domains)
        if question.answer is not None or not others:
            self._withdraw(name, reply.reason)
        elif not question.is_prefix:
            # The other domains can still hold the answer.
            self.candidates = others

    def _score(
        self, name: str, question: Question, scores: Sequence[float | None]
    ) -> None:
        by_id = dict(
            zip((c.entity_id for c in question.candidates), scores, strict=True)
        )
        self.said.append((name, _describe(by_id)))
        kept = [c for c in question.candidates if by_id[c.entity_id] is not None]
        kept.sort(key=lambda c: by_id[c.entity_id] or 0.0, reverse=True)
        gone = {entity_id for entity_id, score in by_id.items() if score is None}
        if gone:
            # A reranker that filters has not judged the candidates after its limit.
            # The answer so far stays, because scores of others do not decide on it.
            gone |= {
                c.entity_id
                for c in self.candidates
                if c.pack_id in question.domains
                and c.entity_id not in by_id
                and c != self.answer
            }
        # Each candidate goes to a place that its level had, so that the candidates
        # of other levels, and those not seen, stay where they are.
        waiting: dict[int, list[CandidateSummary]] = {}
        for candidate in reversed(kept):
            waiting.setdefault(self.levels[candidate.entity_id], []).append(candidate)
        self.candidates = tuple(
            waiting[self.levels[c.entity_id]].pop() if c.entity_id in by_id else c
            for c in self.candidates
            if c.entity_id not in gone
        )
        answer_gone = self.answer is not None and self.answer.entity_id in gone
        if answer_gone or not self.candidates:
            self._withdraw(name, "")

    def _withdraw(self, name: str, reason: str) -> None:
        self.answer, self.chosen_by = None, ""
        self.rejected_by, self.reason = name, reason

    def finish(self) -> Reranking:
        """Return what changed, in a form that a result can keep."""
        # A copy of a candidate cannot read its record, and so does not keep the
        # resolver alive.
        listed = tuple(c.model_copy() for c in self.candidates[:MAX_RESULT_CANDIDATES])
        chosen = self.answer if self.chosen_by else None
        left = {c.entity_id for c in self.candidates}
        guess = None
        if listed and self.levels[listed[0].entity_id] > 0:
            guess = next(c for c in self.question.candidates if c.entity_id in left)
        return Reranking(
            said=tuple(self.said),
            answered_by=tuple(self.answered_by),
            candidates=None if self.candidates == self.question.candidates else listed,
            is_cut=len(self.candidates) > MAX_RESULT_CANDIDATES,
            taken_out=frozenset(self.levels.keys() - left),
            best_guess=None if guess is None else guess.model_copy(),
            chosen=None if chosen is None else chosen.model_copy(),
            chosen_by=self.chosen_by,
            rejected_by=self.rejected_by,
            reason=self.reason,
        )


def _because(reason: str) -> str:
    return f" ({reason})" if reason else ""


def _describe(scores: Mapping[str, float | None]) -> str:
    """Return the scores as text, highest first, with the candidates taken out."""
    ordered = sorted(
        ((entity_id, s) for entity_id, s in scores.items() if s is not None),
        key=lambda pair: -pair[1],
    )
    parts = [f"{entity_id} ({score:g})" for entity_id, score in ordered[:_SCORES_SAID]]
    if len(ordered) > _SCORES_SAID:
        parts.append(f"{len(ordered) - _SCORES_SAID} more")
    text = f"scored {', '.join(parts)}" if parts else ""
    if out := [entity_id for entity_id, score in scores.items() if score is None]:
        shown = ", ".join(out[:_SCORES_SAID])
        more = f" and {len(out) - _SCORES_SAID} more" if len(out) > _SCORES_SAID else ""
        text += ("; " if text else "") + f"took out {shown}{more}"
    return text
