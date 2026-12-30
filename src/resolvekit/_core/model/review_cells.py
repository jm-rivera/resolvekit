"""The context of a question, as cells of a review file."""

from __future__ import annotations

import re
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
CANDIDATE_COLUMN = re.compile(r"cand_\d+_(id|name|score|conf)")
# The columns with a fixed name. A crosswalk of 0.1 has the entity ID.
_ANSWER_COLUMN = re.compile(f"value|chosen|note|entity_id|{FROM_SYSTEM}")
_RESULTS = frozenset({"status", "match_tier", "match_reason"})


def is_question_column(name: str) -> bool:
    """Whether a column of a review file says what a call must have."""
    return name == FROM_SYSTEM or name.startswith(CONTEXT)


def standard_columns(columns: list[str]) -> list[str]:
    """Write the columns of a review file as ``to_review()`` does.

    Capitals and outer spaces do not count. A column that a person added keeps its name,
    such as "Status" beside "status", or in a file that ``to_review()`` did not write.
    Two columns for one part of the context get one name, which the reader refuses.
    """
    generated = {name.strip().lower() for name in columns} >= _RESULTS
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
