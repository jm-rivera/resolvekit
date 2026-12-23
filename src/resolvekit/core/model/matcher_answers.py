"""What the custom matchers said about one row, kept with its result."""

from __future__ import annotations

from dataclasses import dataclass

from resolvekit.capabilities._declarations import Match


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


@dataclass(frozen=True, slots=True)
class RowAnswers:
    """The answers that apply to one row.

    They come from exact matchers or from inexact ones, because an exact answer
    leaves nothing to ask an inexact matcher.

    Attributes:
        exact: Whether an exact matcher answered.
        answers: The matches, in the order of the matchers.
        failed: The name of the matcher that failed, or None.
    """

    exact: bool = False
    answers: tuple[Answer, ...] = ()
    failed: str | None = None
