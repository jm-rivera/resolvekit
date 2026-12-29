"""The warning of ``bulk(to=)`` about rows without a value."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any

from resolvekit.core.api.output_spec import OutputSpec
from resolvekit.core.api.query.match_policy import warn_caller
from resolvekit.core.errors import GroupCoverageError
from resolvekit.core.model import ResolutionResult
from resolvekit.core.util.row_notes import (
    ambiguous_note,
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


def _was_asked(decision: ResolutionResult) -> bool:
    """Whether a row has text to look up, and no crosswalk says to ignore it."""
    if decision._explanation_source in ("missing_input", "crosswalk_ignore"):
        return False
    return decision.query_text is None or decision.query_text.strip() != ""


def _warn_rows(
    rows: _Rows,
    target: Any,
    *,
    resolver: Any,
    causes: dict[str, list[int]],
    corrected: Collection[int] = (),
    advice: str = "",
) -> None:
    """Issue one warning about the rows without a value and the corrected ones.

    Args:
        rows: The distinct rows.
        target: The output that was asked for.
        resolver: Gives the names of the entities.
        causes: Positions of the distinct rows without a value, by the policy that
            accepts them.
        corrected: Positions of the distinct rows read by correcting the spelling.
        advice: Where to find the reasons.
    """
    causes = {policy: found for policy, found in causes.items() if found}
    if not causes and not corrected:
        return
    decisions = rows.decisions
    counts = Counter(rows.indexer)

    def count(positions: Iterable[int]) -> str:
        return counted(sum(counts[position] for position in positions))

    def by_text(positions: Iterable[int]) -> dict[str, int]:
        texts: dict[str, int] = {}
        for position in positions:
            texts.setdefault(decisions[position].query_text or "", position)
        return texts

    def name(position: int) -> str:
        entity_id = rows.answers[position].entity_id
        return resolver._runner.canonical_names_by_id({entity_id}).get(
            entity_id, entity_id
        )

    label = target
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
    if unmatched:
        notes.append(
            f"{count(unmatched)} without a match: {listed(by_text(unmatched), repr)}."
        )
    if ambiguous := causes.get("on_ambiguous"):
        texts = by_text(ambiguous)
        notes.append(
            ambiguous_note(
                count(ambiguous),
                texts,
                lambda text: (c.entity_id for c in decisions[texts[text]].candidates),
            )
        )
    if lacking := causes.get("on_no_value"):
        texts = by_text(lacking)
        found = listed(texts, lambda text: f"{text!r} ({name(texts[text])})")
        notes.append(f"{count(lacking)} matched, but without {label}: {found}.")
    if failed := causes.get("on_error"):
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
        texts = by_text(corrected)
        guesses.append(
            corrected_note(count(corrected), texts, lambda text: name(texts[text]))
        )
    if causes:
        accept = " or ".join(f'{policy}="null"' for policy in causes)
        advice += f" To accept rows without a value, pass {accept}."
    message = row_message(f"to={label}", "gives no value for these", notes, guesses)
    warn_caller(f"{message}\n{advice.strip()}")
