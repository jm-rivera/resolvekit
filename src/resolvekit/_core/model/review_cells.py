"""The context of a question, as cells of a review file."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping
from datetime import date

from resolvekit._core.model.query import ResolutionContext
from resolvekit._core.util.iso_codes import ISO3_TO_ISO2

IGNORE = "IGNORE"
FROM_SYSTEM = "from_system"
CONTEXT = "context."
DATE = f"{CONTEXT}as_of"
# Separates the values in the cell of a field that takes several.
_SEPARATOR = "|"
_LISTS = ("entity_types", "parent_ids")
_MAPPINGS = ("attributes", "hints")


def is_question_column(name: str) -> bool:
    """Whether a column of a review file says what a call must have."""
    return name == FROM_SYSTEM or name.startswith(CONTEXT)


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
        code = cell.upper()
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
