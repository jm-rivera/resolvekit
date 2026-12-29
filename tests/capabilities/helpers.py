"""Capabilities that answer as a test says, and record what they are asked."""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import PlainSerializer

from resolvekit.capabilities import Candidate, Capability, Match, Question

# The version stands for the function, as in a real capability it stands for a model.
type _Answers = Annotated[
    Callable[[list[Question]], Sequence[object]], PlainSerializer(lambda _: None)
]


@dataclass(frozen=True, eq=False)
class Exact(Capability):
    """Answers match() with *function*, which returns a list in question order."""

    name: str
    function: _Answers
    batch_size: int = 256
    version: str | None = None
    overrides_stored: bool = False

    def match_bulk(self, questions: Any) -> Any:
        return dict(zip(questions, self.function(list(questions)), strict=True))


@dataclass(frozen=True, eq=False)
class Inexact(Capability):
    """Answers search() with *function*, which returns a list in question order."""

    name: str
    function: _Answers
    batch_size: int = 256
    version: str | None = None

    def search_bulk(self, questions: Any) -> Any:
        return dict(zip(questions, self.function(list(questions)), strict=True))


def near(score: float, *, accept_from: float = 0.7, **reference: Any) -> Candidate:
    """A candidate that a capability with this threshold gives."""
    return Candidate(**reference, score=score, accept=score >= accept_from)


class Function:
    """Gives each known text its answer, and records each call.

    A call takes *delay* seconds, or only the calls about *slow_on* if given.
    """

    def __init__(
        self,
        known: dict[str, object] | None = None,
        *,
        fails_on: Sequence[str] = (),
        delay: float = 0.0,
        slow_on: str | None = None,
    ) -> None:
        self.known = known or {}
        self.fails_on = set(fails_on)
        self.delay = delay
        self.slow_on = slow_on
        self.calls: list[list[str]] = []
        self.questions: list[Question] = []

    def __call__(self, questions: list[Question]) -> list[object]:
        texts = [question.text for question in questions]
        self.questions += questions
        self.calls.append(texts)
        if self.slow_on is None or self.slow_on in texts:
            time.sleep(self.delay)
        if self.fails_on.intersection(texts):
            raise OSError("no connection")
        return [self.known.get(text) for text in texts]

    @property
    def asked(self) -> list[str]:
        return [text for call in self.calls for text in call]


def fixed(
    answer: Match | Sequence[Candidate] | None, calls: list[list[str]] | None = None
) -> Callable[[list[Question]], list[object]]:
    """A function that gives every text the same answer."""

    def function(questions: list[Question]) -> list[object]:
        if calls is not None:
            calls.append([question.text for question in questions])
        return [answer for _ in questions]

    return function
