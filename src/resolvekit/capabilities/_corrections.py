"""Answers that a person has checked, kept in the file that the person filled in."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import batched
from pathlib import Path
from typing import Annotated, NamedTuple

from pydantic import Field

from resolvekit._core.engine.enrichment import new_name
from resolvekit._core.errors import CorrectionsError
from resolvekit._core.linking.retired import replacement_of
from resolvekit._core.model.entity import EntityRecord
from resolvekit._core.model.review_cells import (
    CONTEXT,
    IGNORE,
    as_text_cells,
    chosen_name,
    folded,
    has_own_text,
    is_question_column,
    plain_cells,
    question_cells,
    read_cells,
    standard_columns,
)
from resolvekit._core.util.decision_csv import CsvTable, read_csv_table, write_csv_table
from resolvekit._core.util.name_forms import plain_text, without_end_stop
from resolvekit._core.util.row_notes import counted
from resolvekit._core.util.user_warnings import warn_user
from resolvekit.capabilities._declarations import (
    Capability,
    Catalogue,
    Fail,
    Match,
    NoOpinion,
    Question,
    Reject,
)

_READ_AT_ONCE = 500
_SHOWN = 10
# The codes that people know countries by. Another system can give one of them to
# another country.
_COUNTRY_CODES = ("iso2", "iso3")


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
    at the end, unless the file has a row for that. If rows that differ only in this way
    disagree, none of them applies to a third spelling, and ``explain()`` names
    them. ``group_of()`` and ``Group.contains()`` read a text without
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
    _file: str = field(default="", init=False, compare=False)
    # The answered rows of that file, with every column, for to_csv().
    _table: CsvTable | None = field(default=None, init=False, compare=False)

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
        file: str = "",
        table: CsvTable | None = None,
    ) -> None:
        object.__setattr__(self, "_file", file)
        object.__setattr__(self, "_table", table)
        object.__setattr__(self, "rows", tuple(rows))
        object.__setattr__(self, "strict", strict)
        object.__setattr__(self, "_numbers", numbers)
        self.__post_init__()

    def __post_init__(self) -> None:
        numbers = getattr(self, "_numbers", ())
        object.__setattr__(self, "_numbers", numbers)
        object.__setattr__(self, "_file", getattr(self, "_file", ""))
        object.__setattr__(self, "_table", getattr(self, "_table", None))
        rows = tuple(map(_kept, self.rows))
        object.__setattr__(self, "rows", rows)
        _index(_read(rows, numbers))

    @classmethod
    def from_csv(cls, path: str | Path, *, strict: bool = True) -> Corrections:
        """Read a review file that a person has filled in.

        ``BulkResult.to_review()`` writes such a file. Only these columns are read, and
        :meth:`to_csv` writes the others back:

        - ``value``: the text.
        - ``chosen``: the entity ID, or ``IGNORE`` for a text that names no entity. A
          row without one is still to be decided and is skipped.
        - ``note``: the reason, which ``explain()`` shows.
        - ``from_system``: the code system that the call must name.
        - ``context.country``, ``context.as_of`` and the other context fields: what
          the context of the call must have. An empty cell asks for nothing.
        - ``cand_1_id``, ``cand_1_name`` and so on: the name that the chosen entity had.
          If it no longer has that name, a warning names the row when the resolver
          opens.

        The apostrophe that ``to_review()`` puts before ``=``, ``+``, ``-`` and ``@``
        at the start of a cell is removed. Rows that have a note or text in another
        column but no choice are counted in a warning.

        A file that ``Crosswalk.to_csv()`` wrote can be read too.

        Args:
            path: UTF-8 file with commas, semicolons or tabs.
            strict: Whether an unknown ID raises when the resolver opens.

        Raises:
            ValueError: If a column is missing, a context column or its value cannot be
                read, or two rows give one text and context different answers.
        """
        path = Path(path)
        rows, numbers, open_rows = [], [], []
        table = _answers(path)
        for number, row in zip(table.numbers, table.rows, strict=True):
            if row["chosen"].strip():
                rows.append(row)
                numbers.append(number)
            elif has_own_text(row):
                open_rows.append(number)
        if open_rows:
            shown = ", ".join(map(str, open_rows[:_SHOWN]))
            if len(open_rows) > _SHOWN:
                shown += ", ..."
            warn_user(
                f"{path.name}: {counted(len(open_rows))} skipped, with a note or an "
                f"added column filled in but nothing in 'chosen' (row {shown}). Only an "
                "entity ID or IGNORE in 'chosen' is an answer"
            )
        found = cls.__new__(cls)
        found._fill(
            rows,
            strict=strict,
            numbers=tuple(numbers),
            file=path.name,
            table=table._replace(rows=rows, numbers=()),
        )
        return found

    def to_csv(self, path: str | Path) -> None:
        """Write the answers to a file that :meth:`from_csv` reads back.

        Answers from :meth:`from_csv` keep every column of their file, such as one
        for the name of the reviewer. A row without a choice is not an answer, so it is
        not written. A recipe or bundle does not keep the columns that ``from_csv``
        does not read.

        Args:
            path: File to create or overwrite, as UTF-8 with a byte order mark.
        """
        table = self._table
        if table is None:
            rows = list(self.rows)
            used = {name for row in rows for name in row}
            columns = ["value", *sorted(used - {"value", "chosen", "note"})]
            table = CsvTable([*columns, "chosen", "note"], rows, ",")
        write_csv_table(Path(path), as_text_cells(table))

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
            _check_ids(rows, catalogue, self._file)
        _warn_renamed(rows, catalogue, self._file)
        yield _OpenCorrections(_index(rows))


class _Row(NamedTuple):
    """One answer, with its context in the form that a call is compared in."""

    text: str
    entity_id: str | None
    note: str
    context: dict[str, object]
    place: str
    # The name of the entity when a person chose it, if the file says so.
    entity_name: str = ""

    @property
    def answer(self) -> Match | Reject:
        if self.entity_id is None:
            return Reject(self.note)
        return Match(id=self.entity_id, reason=self.note)


@dataclass(frozen=True, slots=True, eq=False)
class _OpenCorrections(Capability):
    """The rows of :class:`Corrections`, by their text without capitals, extra spaces and an article."""

    _rows: Mapping[str, Sequence[_Row]]

    def match(  # ty: ignore[invalid-method-override]  # NoOpinion counts as None
        self, question: Question, /
    ) -> Match | Reject | Fail | NoOpinion | None:
        rows = self._applying(question)
        if not rows:
            return None
        text = folded(question.text)
        rows = [row for row in rows if folded(row.text) == text] or rows
        exact = [row for row in rows if row.text == question.text.strip()]
        rows = exact or rows
        most = max(len(row.context) for row in rows)
        rows = [row for row in rows if len(row.context) == most]
        if len({row.entity_id for row in rows}) == 1:
            return rows[0].answer
        places = " and ".join(dict.fromkeys(row.place for row in rows))
        if not exact:  # Nobody decided this spelling.
            return NoOpinion(
                f"{places} give different answers for other spellings of "
                f"{question.text!r}, so none applies. Add a row for this spelling"
            )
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


def _answers(path: Path) -> CsvTable:
    """Read a review file, or a file that a crosswalk wrote as one.

    Raises:
        ValueError: If the file has the columns of neither, or cannot be read.
    """
    table = plain_cells(
        read_csv_table(
            path,
            kind="corrections",
            required=("value",),
            spell=standard_columns,
        )
    )
    if "chosen" in table.columns:
        return table
    if "entity_id" not in table.columns:
        raise ValueError(
            f"corrections CSV must have the columns 'value' and 'chosen'; "
            f"got {table.columns}"
        )
    columns = ["chosen" if name == "entity_id" else name for name in table.columns]
    rows, numbers = [], []
    for number, row in zip(table.numbers, table.rows, strict=True):
        if row["value"].strip():  # A crosswalk could hold a blank text.
            cells = dict(zip(columns, row.values(), strict=True))
            rows.append(cells | {"chosen": cells["chosen"].strip() or IGNORE})
            numbers.append(number)
    return table._replace(columns=columns, rows=rows, numbers=numbers)


def _kept(row: Mapping[str, str]) -> dict[str, str]:
    """Return the cells of a row that a later run needs."""
    chosen = row.get("chosen", "").strip()
    row = {**row, "chosen": IGNORE if chosen.upper() == IGNORE else chosen}
    name_then = chosen_name(row)
    kept = {"cand_1_id": chosen, "cand_1_name": name_then} if name_then else {}
    return kept | {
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
        text, chosen = row.get("value", "").strip(), row.get("chosen", "")
        place = (
            f"row {numbers[index]}"
            if numbers
            else f"the answer for {row.get('value', '')!r}"
        )
        if not text:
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
                chosen_name(row),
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


def _warn_renamed(rows: Sequence[_Row], catalogue: Catalogue, file: str) -> None:
    """Warn about the answers whose ID no longer has the name that was chosen."""
    named = [row for row in rows if row.entity_name and row.entity_id is not None]
    ids = {str(row.entity_id) for row in named}
    entities = {
        entity_id: entity
        for some in batched(ids, _READ_AT_ONCE)
        for entity_id, entity in catalogue.get(some).items()
    }

    def read(entity_id: str) -> EntityRecord | None:
        return catalogue.get([entity_id]).get(entity_id)

    lines = [
        f"  {row.place}: {row.entity_id} was {row.entity_name!r} and is {now!r}"
        for row in named
        if (entity := entities.get(str(row.entity_id))) is not None
        and (now := new_name(entity, row.entity_name, read))
    ]
    if not lines:
        return
    if (left := len(lines) - _SHOWN) > 0:
        lines = [*lines[:_SHOWN], f"  and {left} more"]
    where = f"{file}: " if file else ""
    warn_user(
        "\n".join(
            [
                f"{where}the ID of these answers has another name than when it was "
                "chosen, so it may belong to another entity:",
                *lines,
                "Choose the entity again. If it is the same one, write its new name in "
                "the cell of the candidate, or empty that cell.",
            ]
        )
    )


def _check_ids(rows: Sequence[_Row], catalogue: Catalogue, file: str) -> None:
    """Raise ``CorrectionsError`` if the loaded data lacks an ID."""
    ids = {row.entity_id for row in rows if row.entity_id is not None}
    unknown = ids - _loaded(ids, catalogue)
    current = {old: new for old in unknown if (new := replacement_of(old))}
    replaced = _loaded(current.values(), catalogue)
    unknown -= {old for old, new in current.items() if new in replaced}
    if not unknown:
        return
    wrong = [row for row in rows if row.entity_id in unknown]
    meant = _meant([str(row.entity_id) for row in wrong[:_SHOWN]], catalogue)
    domains = " and ".join(map(repr, sorted(catalogue.domains)))
    searched = f"{'domain' if len(catalogue.domains) == 1 else 'domains'} {domains}"
    lines = []
    for row in wrong[:_SHOWN]:
        line = f"{row.place}: no entity of the {searched} has the ID {row.entity_id!r}"
        if found := meant.get(folded(str(row.entity_id))):
            line += f". Did you mean {found!r}?"
        lines.append(line)
    raise CorrectionsError(
        [str(row.entity_id) for row in wrong], lines=lines, file=file
    )


def _loaded(ids: Iterable[str], catalogue: Catalogue) -> set[str]:
    return {
        entity_id
        for some in batched(ids, _READ_AT_ONCE)
        for entity_id in catalogue.get(some)
    }


def _meant(wrong: Sequence[str], catalogue: Catalogue) -> dict[str, str]:
    """Return the entity that each folded text names by a code, a name or part of its ID.

    A text that could mean several entities, or that is only similar to a name, is
    left out.
    """
    given = set(map(folded, wrong))
    owners: dict[str, dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))
    for entity in catalogue.entities():
        entity_id, codes = entity.entity_id, entity.codes_dict
        held = [
            (0, entity_id),
            (1, entity_id.rpartition("/")[2]),
            *((1, code) for name in _COUNTRY_CODES if (code := codes.get(name))),
            (2, entity.canonical_name),
            *((2, name.value) for name in entity.names),
            *((3, code) for code in codes.values()),
        ]
        for rank, text in held:
            if (asked := folded(text)) in given:
                owners[asked][rank].add(entity_id)
    found = {}
    for text, by_rank in owners.items():
        first = by_rank[min(by_rank)]
        if len(first) == 1:
            [found[text]] = first
    return found
