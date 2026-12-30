"""Answers that a person has checked, kept in the file that the person filled in."""

from __future__ import annotations

import difflib
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import batched
from pathlib import Path
from typing import Annotated, NamedTuple

from pydantic import Field

from resolvekit._core.errors import CorrectionsError
from resolvekit._core.linking.retired import replacement_of
from resolvekit._core.model.review_cells import (
    CONTEXT,
    IGNORE,
    folded,
    is_question_column,
    question_cells,
    read_cells,
)
from resolvekit._core.util.decision_csv import CsvTable, read_csv_table, write_csv_table
from resolvekit._core.util.name_forms import plain_text, without_end_stop
from resolvekit.capabilities._declarations import (
    Capability,
    Catalogue,
    Fail,
    Match,
    Question,
    Reject,
)

_READ_AT_ONCE = 500
_SHOWN = 10


@dataclass(frozen=True, slots=True, init=False, repr=False)
class Corrections(Capability):
    """Answers that a person has checked, which win over every other match.

    ``resolve()``, ``bulk()``, ``parse()``, ``group_of()`` and the methods built on
    them follow the answers, also for blocklisted texts and for codes given with
    ``from_system=``. A filter of the call still applies: an answer that it excludes
    gives no match.

    A row with a context applies to the calls that have at least that context. Among
    the rows that apply, the exact text goes before the same text with other capitals
    or spaces, that goes before a text that differs by a leading "the" or quotation marks, and then
    the row with the most context wins. A row also applies to its text with a full stop
    at the end, unless the file has a row for that. ``group_of()`` and ``Group.contains()`` read a text without
    its date, so they use only the rows without a context.

    Attributes:
        rows: The answers, with the columns of the file as keys.
        strict: Whether an ID that the loaded data lacks raises ``CorrectionsError``
            when the resolver opens. Otherwise its text has no match.
    """

    version = "1"
    overrides_stored = True

    rows: Annotated[tuple[dict[str, str], ...], Field(strict=False)]
    strict: bool = True
    # Where the rows were read, for errors. A recipe does not keep it.
    _numbers: tuple[int, ...] = field(default=(), init=False, compare=False)

    def __init__(
        self, answers: Mapping[str, str | Reject], *, strict: bool = True
    ) -> None:
        """Take the answers from a dictionary.

        Args:
            answers: The entity ID of each text, or ``Reject("reason")`` for a text
                that names no entity.
            strict: Whether an unknown ID raises when the resolver opens.

        Raises:
            ValueError: If a text or an ID is blank.
        """
        rows = []
        for text, answer in answers.items():
            if isinstance(answer, Reject):
                rows.append({"value": text, "chosen": IGNORE, "note": answer.reason})
            elif isinstance(answer, str):
                rows.append({"value": text, "chosen": answer})
            else:
                raise TypeError(
                    f"the answer for {text!r} must be an entity ID or Reject(), "
                    f"got {type(answer).__name__}"
                )
        self._fill(rows, strict=strict)

    def _fill(
        self,
        rows: Iterable[Mapping[str, str]],
        *,
        strict: bool,
        numbers: tuple[int, ...] = (),
    ) -> None:
        object.__setattr__(self, "rows", tuple(rows))
        object.__setattr__(self, "strict", strict)
        object.__setattr__(self, "_numbers", numbers)
        self.__post_init__()

    def __post_init__(self) -> None:
        numbers = getattr(self, "_numbers", ())
        object.__setattr__(self, "_numbers", numbers)
        rows = tuple(map(_kept, self.rows))
        object.__setattr__(self, "rows", rows)
        _index(_read(rows, numbers))

    @classmethod
    def from_csv(cls, path: str | Path, *, strict: bool = True) -> Corrections:
        """Read a review file that a person has filled in.

        ``BulkResult.to_review()`` writes such a file. Only these columns are read:

        - ``value``: the text.
        - ``chosen``: the entity ID, or ``IGNORE`` for a text that names no entity. A
          row without one is still to be decided and is skipped.
        - ``note``: the reason, which ``explain()`` shows.
        - ``from_system``: the code system that the call must name.
        - ``context.country``, ``context.as_of`` and the other context fields: what
          the context of the call must have. An empty cell asks for nothing.

        A file that ``Crosswalk.to_csv()`` wrote can be read too.

        Args:
            path: UTF-8 file with commas or semicolons.
            strict: Whether an unknown ID raises when the resolver opens.

        Raises:
            ValueError: If a column is missing, a context column or its value cannot be
                read, or two rows give one text and context different answers.
        """
        rows, numbers = [], []
        for number, row in _answers(Path(path)):
            if row["chosen"].strip():
                rows.append(row)
                numbers.append(number)
        found = cls.__new__(cls)
        found._fill(rows, strict=strict, numbers=tuple(numbers))
        return found

    def to_csv(self, path: str | Path) -> None:
        """Write the answers to a file that :meth:`from_csv` reads back.

        Args:
            path: File to create or overwrite, as UTF-8 with a byte order mark.
        """
        used = {name for row in self.rows for name in row}
        columns = ["value", *sorted(used - {"value", "chosen", "note"})]
        write_csv_table(
            Path(path),
            CsvTable([*columns, "chosen", "note"], list(self.rows), ","),
        )

    def __len__(self) -> int:
        """Return the number of answers."""
        return len(self.rows)

    def __repr__(self) -> str:
        """Show the number of answers, because there can be thousands."""
        return f"Corrections({len(self.rows)} answers)"

    @property
    def hint_keys(self) -> frozenset[str]:
        """The hints that a row asks for."""
        prefix = f"{CONTEXT}hints."
        return frozenset(
            name.removeprefix(prefix)
            for row in self.rows
            for name in row
            if name.startswith(prefix)
        )

    @contextmanager
    def open(self, catalogue: Catalogue, /) -> Iterator[Capability]:
        """Look the IDs up, and index the rows by their text."""
        rows = _read(self.rows, self._numbers)
        if self.strict:
            _check_ids(rows, catalogue)
        yield _OpenCorrections(_index(rows))


class _Row(NamedTuple):
    """One answer, with its context in the form that a call is compared in."""

    text: str
    entity_id: str | None
    note: str
    context: dict[str, object]
    place: str

    @property
    def answer(self) -> Match | Reject:
        if self.entity_id is None:
            return Reject(self.note)
        return Match(id=self.entity_id, reason=self.note)


@dataclass(frozen=True, slots=True, eq=False)
class _OpenCorrections(Capability):
    """The rows of :class:`Corrections`, by their text without capitals, extra spaces and an article."""

    _rows: Mapping[str, Sequence[_Row]]

    def match(self, question: Question, /) -> Match | Reject | Fail | None:
        rows = self._applying(question)
        if not rows:
            return None
        text = folded(question.text)
        rows = [row for row in rows if folded(row.text) == text] or rows
        exact = [row for row in rows if row.text == question.text]
        rows = exact or rows
        most = max(len(row.context) for row in rows)
        rows = [row for row in rows if len(row.context) == most]
        if len({row.entity_id for row in rows}) == 1:
            return rows[0].answer
        if not exact:  # Nobody decided this spelling.
            return None
        places = " and ".join(row.place for row in rows)
        return Fail(
            f"corrections: {places} both apply to {question.text!r}, and give "
            "different answers"
        )

    def _applying(self, question: Question) -> Sequence[_Row]:
        """Return the rows of the text whose context the call has."""
        key = _without_article(question.text)
        rows = self._rows.get(key) or self._rows.get(without_end_stop(key), ())
        if not any(row.context for row in rows):
            return rows
        cells = question_cells(question.context, question.from_system)
        given = read_cells(cells)
        return [row for row in rows if row.context.items() <= given.items()]


def _without_article(text: str) -> str:
    """Return the folded text without a leading "the", which parse() keeps.

    Quotation marks around the text and unseen characters are left out too.
    """
    return folded(plain_text(text) or text).removeprefix("the ")


def _answers(path: Path) -> Iterator[tuple[int, dict[str, str]]]:
    """Yield the rows of a review file, or of a file that a crosswalk wrote.

    Raises:
        ValueError: If the file has the columns of neither, or cannot be read.
    """
    table = read_csv_table(path, kind="corrections", required=("value",))
    for name in table.columns:
        meant = name.strip().lower()
        if is_question_column(meant) and not is_question_column(name):
            raise ValueError(f"corrections: write the column {name!r} as {meant!r}")
    if "chosen" in table.columns:
        yield from zip(table.numbers, table.rows, strict=True)
    elif "entity_id" in table.columns:
        for number, row in zip(table.numbers, table.rows, strict=True):
            if row["value"].strip():  # A crosswalk could hold a blank text.
                chosen = row["entity_id"].strip() or IGNORE
                yield number, {"value": row["value"], "chosen": chosen}
    else:
        raise ValueError(
            f"corrections CSV must have the columns 'value' and 'chosen'; "
            f"got {table.columns}"
        )


def _kept(row: Mapping[str, str]) -> dict[str, str]:
    """Return the cells of a row that a later run needs."""
    chosen = row.get("chosen", "").strip()
    row = {**row, "chosen": IGNORE if chosen.upper() == IGNORE else chosen}
    return {
        name: cell if name == "value" else cell.strip()
        for name, cell in row.items()
        if name in ("value", "chosen")
        or ((name == "note" or is_question_column(name)) and cell.strip())
    }


def _read(rows: Sequence[dict[str, str]], numbers: Sequence[int]) -> list[_Row]:
    """Read the cells of each row.

    Raises:
        ValueError: If a cell cannot be read.
    """
    read = []
    for index, row in enumerate(rows):
        text, chosen = row.get("value", ""), row.get("chosen", "")
        place = f"row {numbers[index]}" if numbers else f"the answer for {text!r}"
        if not text.strip():
            raise ValueError(f"corrections: {place} has no text")
        if not chosen:
            raise ValueError(f"corrections: {place} has no entity ID")
        cells = {name: cell for name, cell in row.items() if is_question_column(name)}
        try:
            context = read_cells(cells)
        except ValueError as error:
            raise ValueError(f"corrections: in {place}, {error}") from None
        read.append(
            _Row(
                text,
                None if chosen == IGNORE else chosen,
                row.get("note", ""),
                context,
                place,
            )
        )
    return read


def _index(rows: Sequence[_Row]) -> dict[str, list[_Row]]:
    """Group the rows by their text without capitals, extra spaces and an article.

    Raises:
        ValueError: If two rows give one text and context different answers.
    """
    index: dict[str, list[_Row]] = defaultdict(list)
    decided: dict[tuple[str, frozenset[tuple[str, object]]], _Row] = {}
    for row in rows:
        other = decided.setdefault((row.text, frozenset(row.context.items())), row)
        if other.entity_id != row.entity_id:
            raise ValueError(
                f"corrections: {other.place} and {row.place} give {row.text!r} "
                "different answers. Keep one, or tell them apart with a context "
                "column, such as 'context.country'"
            )
        index[_without_article(row.text)].append(row)
    return dict(index)


def _check_ids(rows: Sequence[_Row], catalogue: Catalogue) -> None:
    """Raise ``CorrectionsError`` if the loaded data lacks an ID."""
    ids = {row.entity_id for row in rows if row.entity_id is not None}
    unknown = ids - _loaded(ids, catalogue)
    current = {old: new for old in unknown if (new := replacement_of(old))}
    replaced = _loaded(current.values(), catalogue)
    unknown -= {old for old, new in current.items() if new in replaced}
    if not unknown:
        return
    wrong = [row for row in rows if row.entity_id in unknown]
    nearest = _nearest([str(row.entity_id) for row in wrong[:_SHOWN]], catalogue)
    lines = []
    for row in wrong[:_SHOWN]:
        line = f"{row.place}: no loaded entity has the ID {row.entity_id!r}"
        if close := nearest.get(str(row.entity_id)):
            line += f". Did you mean {close!r}?"
        lines.append(line)
    raise CorrectionsError([str(row.entity_id) for row in wrong], lines=lines)


def _loaded(ids: Iterable[str], catalogue: Catalogue) -> set[str]:
    return {
        entity_id
        for some in batched(ids, _READ_AT_ONCE)
        for entity_id in catalogue.get(some)
    }


def _nearest(wrong: Sequence[str], catalogue: Catalogue) -> dict[str, str]:
    """Return the ID that a person most likely meant, from a code, a name or a typo."""
    left = {folded(text): text for text in wrong}
    # A match at the end of an ID goes before a name, and a name before a code.
    ranked: dict[str, tuple[int, str]] = {}
    ids: list[str] = []
    for entity in catalogue.entities():
        entity_id = entity.entity_id
        ids.append(entity_id)
        held = [
            (0, entity_id),
            (0, entity_id.rpartition("/")[2]),
            (1, entity.canonical_name),
            *((2, code) for code in entity.codes_dict.values()),
        ]
        for rank, text in held:
            if (given := left.get(folded(text))) is not None:
                ranked[given] = min(ranked.get(given, (3, "")), (rank, entity_id))
    found = {text: entity_id for text, (_, entity_id) in ranked.items()}
    for text in wrong:
        if text not in found and (close := _closest(text, ids)):
            found[text] = close
    return found


def _closest(text: str, ids: Sequence[str]) -> str | None:
    """Return the ID spelt most like *text*, unless two are equally close."""
    close = difflib.get_close_matches(text, ids, n=2, cutoff=0.8)
    likeness = [difflib.SequenceMatcher(None, one, text).ratio() for one in close]
    return close[0] if close and len(set(likeness)) == len(close) else None
