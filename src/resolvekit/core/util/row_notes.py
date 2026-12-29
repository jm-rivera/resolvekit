"""Wording of the warnings that count the rows of a column."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from itertools import islice

# How many examples a warning gives.
LISTED = 3


def listed[T](items: Collection[T], say: Callable[[T], str] = str) -> str:
    """Join the first few items, and count the rest."""
    rest = len(items) - LISTED
    shown = "; ".join(map(say, islice(items, LISTED)))
    return shown + (f"; and {rest} more" if rest > 0 else "")


def counted(count: int, noun: str = "row") -> str:
    """Say a number of things."""
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


def ambiguous_note(
    rows: str, texts: Collection[str], meanings: Callable[[str], Iterable[str]]
) -> str:
    """Describe the rows whose text could mean several entities.

    Args:
        rows: The number of rows, in words.
        texts: The distinct texts.
        meanings: Gives the IDs of the entities that a text could mean.
    """

    def say(text: str) -> str:
        return f"{text!r} ({' or '.join(islice(meanings(text), LISTED))})"

    return f"{rows} ambiguous: {listed(texts, say)}."


def corrected_note(
    rows: str, texts: Collection[str], name: Callable[[str], str]
) -> str:
    """Describe the rows that were read by correcting the spelling.

    Args:
        rows: The number of rows, in words.
        texts: The distinct texts.
        name: Gives the name of the entity that a text was read as.
    """
    read = listed(texts, lambda text: f"{text!r} read as {name(text)}")
    return f"{rows} with a spelling correction: {read}."


def row_message(
    name: str, answer: str, notes: Collection[str], guesses: Collection[str]
) -> str:
    """Describe the rows without a value and the rows that need a check.

    Args:
        name: What was asked for.
        answer: What the rows in *notes* got.
        notes: One line for each cause.
        guesses: One line for each kind of reading that the user should check.

    Returns:
        The message, or an empty string when there is nothing to say.
    """
    parts = []
    if notes:
        parts.append("\n  ".join((f"{name} {answer}:", *notes)))
    if guesses:
        title = "Check how these were read:"
        parts.append("\n  ".join((title if notes else f"{name}. {title}", *guesses)))
    return "\n".join(parts)
