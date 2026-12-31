"""The warning of ``bulk(to=)`` about rows without a value."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any

from resolvekit._core.api.output_spec import OutputSpec, OutputTarget
from resolvekit._core.api.query.match_policy import warn_caller
from resolvekit._core.errors import GroupCoverageError
from resolvekit._core.model import ReasonCode, ResolutionResult
from resolvekit._core.model.row_outcome import MatchOutput
from resolvekit._core.util.row_notes import (
    LISTED,
    ambiguous_note,
    code_note,
    corrected_note,
    counted,
    listed,
    row_message,
)


@dataclass(frozen=True, slots=True)
class _Rows:
    """The distinct rows of a column.

    Attributes:
        decisions: What the resolver found for each distinct row.
        answers: What the policies make of each decision: a resolved result, None, or
            the input that ``on_error="keep"`` keeps.
        indexer: The position of each row in the other two.
    """

    decisions: list[ResolutionResult]
    answers: list[Any]
    indexer: list[int]


def _warn_rows(
    rows: _Rows,
    target: Any,
    *,
    resolver: Any,
    column: Any,
    causes: dict[str, list[int]],
    corrected: Collection[int] = (),
    codes: Collection[int] = (),
    advice: str = "",
) -> None:
    """Issue one warning about the rows without a value and those to check.

    Args:
        rows: The distinct rows.
        target: The output that was asked for.
        resolver: Gives the names of the entities.
        column: The name of the column, or None.
        causes: Positions of the distinct rows without a value, by the policy that
            accepts them.
        corrected: Positions of the distinct rows read by correcting the spelling.
        codes: Positions of the distinct rows read as a code.
        advice: Where to find the reasons.
    """
    causes = {policy: found for policy, found in causes.items() if found}
    if not causes and not corrected and not codes:
        return
    decisions = rows.decisions
    counts = Counter(rows.indexer)

    def count(positions: Iterable[int]) -> str:
        return counted(sum(counts[position] for position in positions))

    def text(position: int) -> str:
        return decisions[position].query_text or ""

    def read_as(positions: Iterable[int]) -> dict[tuple[str, str], None]:
        # The context of a row can change what its text means.
        return dict.fromkeys(
            (text(position), rows.answers[position].entity_id) for position in positions
        )

    def name(entity_id: str) -> str:
        return resolver._runner.canonical_names_by_id({entity_id}).get(
            entity_id, entity_id
        )

    label = target.raw if isinstance(target, (OutputTarget, MatchOutput)) else target
    if isinstance(target, OutputSpec):
        chain = [one.raw for one in target.chain]
        label = chain[0] if len(chain) == 1 else chain
    label = repr(label) if isinstance(label, (str, list)) else label.__name__

    notes = []
    unmatched = causes.get("on_no_match", [])
    if uncovered := [
        position
        for position in unmatched
        if decisions[position]._explanation_source == "group_coverage"
    ]:
        causes_of = (decisions[position]._cause for position in uncovered)
        starts = dict.fromkeys(
            f"{cause.error.name} on {cause.error.history_from}"
            for cause in causes_of
            if cause is not None and isinstance(cause.error, GroupCoverageError)
        )
        notes.append(
            f"{count(uncovered)} with a date before the first date of a group in "
            f"parent_ids: {listed(starts)}."
        )
        unmatched = sorted({*unmatched} - {*uncovered})
    if outdated := [
        position for position in unmatched if decisions[position]._out_of_date
    ]:
        dates = dict.fromkeys(
            note for position in outdated for note in decisions[position]._out_of_date
        )
        shown = listed([note.removesuffix(".") for note in dates])
        notes.append(
            f"{count(outdated)} with a match that is not valid on its date: {shown}."
        )
        unmatched = sorted({*unmatched} - {*outdated})
    if unmatched:
        texts = dict.fromkeys(map(text, unmatched))
        notes.append(f"{count(unmatched)} without a match: {listed(texts, repr)}.")
    if ambiguous := causes.get("on_ambiguous"):
        # Only the listed candidates count, so that no example repeats.
        meanings = dict.fromkeys(
            (
                text(position),
                tuple(c.entity_id for c in decisions[position].candidates[:LISTED]),
            )
            for position in ambiguous
        )
        notes.append(ambiguous_note(count(ambiguous), meanings))
    if lacking := causes.get("on_no_value"):
        found = listed(read_as(lacking), lambda one: f"{one[0]!r} ({name(one[1])})")
        notes.append(f"{count(lacking)} matched, but without {label}: {found}.")
    failed = causes.get("on_error", [])
    if late := [
        position
        for position in failed
        if ReasonCode.TIMEOUT in decisions[position].reasons
    ]:
        texts = dict.fromkeys(map(text, late))
        notes.append(f"{count(late)} that ran out of time: {listed(texts, repr)}.")
        failed = sorted({*failed} - {*late})
    if failed:
        reasons = dict.fromkeys(
            (decisions[position].query_text, *decisions[position].reasons[:1])
            for position in failed
        )
        found = listed(
            reasons,
            lambda one: (
                ("a value" if one[0] is None else repr(one[0]))
                + "".join(f" ({reason})" for reason in one[1:])
            ),
        )
        notes.append(f"{count(failed)} with an error: {found}.")
    guesses = []
    if corrected:
        guesses.append(corrected_note(count(corrected), read_as(corrected), name))
    if codes:
        guesses.append(code_note(count(codes), read_as(codes), name))
        advice += (
            " If the column holds codes, pass the name of their system as from_system=."
        )
    if causes:
        accept = " or ".join(f'{policy}="null"' for policy in causes)
        advice += f" To accept rows without a value, pass {accept}."
    asked = f"to={label}"
    # The name of a Series can be any value, also one that cannot be compared.
    if column is not None and not (isinstance(column, str) and not column):
        asked += f" of column {column!r}"
    message = row_message(asked, "gives no value for these", notes, guesses)
    warn_caller(f"{message}\n{advice.strip()}")
