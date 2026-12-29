"""Read the CSV files that people edit in a spreadsheet."""

from __future__ import annotations

import csv
from collections.abc import Collection
from pathlib import Path
from typing import NamedTuple


class CsvTable(NamedTuple):
    """The columns, rows and delimiter of a CSV file."""

    columns: list[str]
    rows: list[dict[str, str]]
    delimiter: str


def read_csv_table(path: Path, *, kind: str, required: Collection[str]) -> CsvTable:
    """Read a UTF-8 file, with or without a byte order mark.

    A spreadsheet saves with semicolons where the comma is the decimal mark, so a
    header with semicolons and no comma is split at the semicolons.

    Args:
        path: File to read.
        kind: What the file holds, for the error, such as ``"review"``.
        required: Columns that the file must have.

    Raises:
        ValueError: A required column is missing, or a row has more cells than
            the header.
    """
    with path.open(newline="", encoding="utf-8-sig") as fh:
        header = fh.readline()
        delimiter = ";" if ";" in header and "," not in header else ","
        fh.seek(0)
        reader = csv.DictReader(fh, delimiter=delimiter, restval="")
        columns = list(reader.fieldnames or ())
        if not set(required) <= set(columns):
            names = ",".join(map(repr, required))
            raise ValueError(f"{kind} CSV must have columns {names}; got {columns}")
        rows = list(reader)
    for row in rows:
        # DictReader puts the cells beyond the header under None.
        if None in row:
            raise ValueError(
                f"{kind} CSV row for {row['value']!r} has too many cells. "
                "Quote a cell that holds a comma"
            )
    return CsvTable(columns, rows, delimiter)
