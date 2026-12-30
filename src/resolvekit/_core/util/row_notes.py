"""Wording of the warnings that count the rows of a column."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from itertools import islice

# What a table without an ID column means for the IDs that somebody keeps.
UNSTABLE_IDS = (
    "entity IDs follow the row order. Saved IDs can point to other entities when the "
    "table changes"
)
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


def ambiguous_note(rows: str, readings: Collection[tuple[str, Iterable[str]]]) -> str:
    """Describe the rows whose text could mean several entities.

    Args:
        rows: The number of rows, in words.
        readings: The distinct texts, each with the IDs of the entities it could mean.
    """

    def say(reading: tuple[str, Iterable[str]]) -> str:
        text, meanings = reading
        return f"{text!r} ({' or '.join(islice(meanings, LISTED))})"

    return f"{rows} ambiguous: {listed(readings, say)}."


def corrected_note(
    rows: str, readings: Collection[tuple[str, str]], name: Callable[[str], str]
) -> str:
    """Describe the rows that were read by correcting the spelling.

    Args:
        rows: The number of rows, in words.
        readings: The distinct texts, each with the ID of the entity it was read as.
        name: Gives the name of an entity.
    """
    read = listed(readings, lambda one: f"{one[0]!r} read as {name(one[1])}")
    return f"{rows} with a spelling correction: {read}."


def code_note(
    rows: str, readings: Collection[tuple[str, str]], name: Callable[[str], str]
) -> str:
    """Describe the rows whose text was read as a code.

    Args:
        rows: The number of rows, in words.
        readings: The distinct texts, each with the ID of the entity it was read as.
        name: Gives the name of an entity.
    """
    read = listed(readings, lambda one: f"{one[0]!r} read as {name(one[1])}")
    return f"{rows} read as a code: {read}."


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
