"""The context of a question, as cells of a review file."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from datetime import date

from resolvekit._core.model.query import ResolutionContext
from resolvekit._core.util.decision_csv import CsvTable
from resolvekit._core.util.iso_codes import ISO3_TO_ISO2, iso_code_of

IGNORE = "IGNORE"
FROM_SYSTEM = "from_system"
CONTEXT = "context."
DATE = f"{CONTEXT}as_of"
# Separates the values in the cell of a field that takes several.
_SEPARATOR = "|"
_LISTS = ("entity_types", "parent_ids")
_MAPPINGS = ("attributes", "hints")
CANDIDATE_COLUMN = re.compile(r"cand_\d+_(id|name|score|conf)")
# The columns with a fixed name.
_ANSWER_COLUMN = re.compile(f"value|chosen|note|{FROM_SYSTEM}")
# A crosswalk of 0.1 has the ID here. Beside "chosen", it is a column of a person.
_CROSSWALK_ID = "entity_id"
_RESULTS = frozenset({"status", "match_tier", "match_reason"})
# A spreadsheet runs a cell that starts like this. An apostrophe before it makes it
# text. A text that has one already gets another, so that one can always be removed.
_FORMULA = re.compile(r"'*[=+\-@\t\r\n]")


def is_question_column(name: str) -> bool:
    """Whether a column of a review file says what a call must have."""
    return name == FROM_SYSTEM or name.startswith(CONTEXT)


def _is_standard(name: str) -> bool:
    return (
        name in _RESULTS
        or is_question_column(name)
        or bool(_ANSWER_COLUMN.fullmatch(name) or CANDIDATE_COLUMN.fullmatch(name))
    )


def as_text_cells(table: CsvTable) -> CsvTable:
    """Return the table so that a spreadsheet reads no cell of it as a formula.

    A column that a person added is left as it is.
    """
    return _with_cells(table, lambda cell: f"'{cell}" if _FORMULA.match(cell) else cell)


def plain_cells(table: CsvTable) -> CsvTable:
    """Return the table without what :func:`as_text_cells` added."""
    return _with_cells(
        table,
        lambda cell: (
            cell[1:] if cell.startswith("'") and _FORMULA.match(cell) else cell
        ),
    )


def _with_cells(table: CsvTable, change: Callable[[str], str]) -> CsvTable:
    standard = {name for name in table.columns if _is_standard(name)}
    rows = [
        {name: change(cell) if name in standard else cell for name, cell in row.items()}
        for row in table.rows
    ]
    return table._replace(rows=rows)


def has_own_text(row: Mapping[str, str]) -> bool:
    """Whether a person wrote a note, or anything in a column of their own."""
    return any(
        cell.strip()
        for name, cell in row.items()
        if name == "note" or not _is_standard(name)
    )


def chosen_name(row: Mapping[str, str]) -> str:
    """Return the name that the row gives to the entity in ``chosen``, or no text."""
    chosen = row.get("chosen", "").strip()
    for name, cell in row.items():
        column = CANDIDATE_COLUMN.fullmatch(name)
        if chosen and column and column[1] == "id" and cell.strip() == chosen:
            return row.get(f"{name.removesuffix('id')}name", "").strip()
    return ""


def standard_columns(columns: list[str]) -> list[str]:
    """Write the columns of a review file as ``to_review()`` does.

    Capitals and outer spaces do not count. A column that a person added keeps its name,
    such as "Status" beside "status", or in a file that ``to_review()`` did not write.
    Two columns for one part of the context get one name, which the reader refuses.
    """
    spelt = {name.strip().lower() for name in columns}
    generated = spelt >= _RESULTS
    if "chosen" not in spelt:
        columns = [
            _CROSSWALK_ID
            if name.strip().lower() == _CROSSWALK_ID and _CROSSWALK_ID not in columns
            else name
            for name in columns
        ]
    return [
        meant
        if (meant := _standard(name, generated=generated)) not in columns
        or is_question_column(meant)
        else name
        for name in columns
    ]


def _standard(name: str, *, generated: bool) -> str:
    text = name.strip()
    lower = text.lower()
    if _ANSWER_COLUMN.fullmatch(lower) or (
        generated and (lower in _RESULTS or CANDIDATE_COLUMN.fullmatch(lower))
    ):
        return lower
    if lower.startswith(CONTEXT):
        # The name of an attribute or a hint is the user's own.
        prefix, field, *own = text.split(".", 2)
        return ".".join([prefix.lower(), field.lower(), *own])
    return name


def question_cells(
    context: ResolutionContext | None, from_system: str | None
) -> dict[str, str]:
    """Return a cell for each part of the context that is set, and the code system."""
    cells = {} if from_system is None else {FROM_SYSTEM: from_system}
    if context is None:
        return cells
    if context.country is not None:
        cells[f"{CONTEXT}country"] = context.country
    if context.as_of is not None:
        cells[DATE] = context.as_of.isoformat()
    for name in _LISTS:
        if values := getattr(context, name):
            cells[CONTEXT + name] = _cell(sorted(values))
    for name in _MAPPINGS:
        for key, value in sorted(getattr(context, name).items()):
            many = value if isinstance(value, tuple) else (value,)
            cells[f"{CONTEXT}{name}.{key}"] = _cell(many)
    return cells


def _cell(values: Iterable[object]) -> str:
    return _SEPARATOR.join(
        # A spreadsheet saves 1.0 as 1.
        str(int(value) if isinstance(value, float) and value.is_integer() else value)
        for value in values
    )


def read_cells(cells: Mapping[str, str]) -> dict[str, object]:
    """Return the cells in a form in which equal contexts are equal.

    Capitals, extra spaces and the order of several values do not count, and a
    country is the same by its two-letter and its three-letter code.

    Raises:
        ValueError: If a column names no context field, or a cell cannot be read.
    """
    return {name: _read_cell(name, cell) for name, cell in cells.items()}


def _read_cell(column: str, cell: str) -> object:
    if column == FROM_SYSTEM:
        return cell.casefold()
    name = column.removeprefix(CONTEXT)
    if column == DATE:
        try:
            return date.fromisoformat(cell)
        except ValueError:
            raise ValueError(
                f"{column!r} holds {cell!r}. Write a date as 2024-12-31"
            ) from None
    if name == "country":
        code = iso_code_of(cell)
        if not (code.isalpha() and len(code) in (2, 3)):
            raise ValueError(
                f"{column!r} holds {cell!r}. Write an ISO code of two or three letters"
            )
        return ISO3_TO_ISO2.get(code, code)
    group, _, key = name.partition(".")
    if name in _LISTS or (group in _MAPPINGS and key):
        return frozenset(map(folded, cell.split(_SEPARATOR)))
    raise ValueError(
        f"the column {column!r} names no context field. The fields are "
        f"{', '.join(ResolutionContext.model_fields)}. After attributes and hints "
        "comes a name, as in 'context.hints.donor'"
    )


def folded(text: str) -> str:
    """Return the text without capitals, extra spaces and other ways to spell accents."""
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()
