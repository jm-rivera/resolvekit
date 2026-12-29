"""Read and write the CSV files that people edit in a spreadsheet."""

from __future__ import annotations

import csv
import shutil
import tempfile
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

    A spreadsheet saves with semicolons where the comma is the decimal mark, so
    either may separate the columns.

    Args:
        path: File to read.
        kind: What the file holds, for the error, such as ``"review"``.
        required: Columns that the file must have.

    Raises:
        ValueError: A required column is missing, two columns have one name, or a
            row lacks a required cell or has more cells than the header.
    """
    for delimiter in (",", ";"):
        with path.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh, delimiter=delimiter)
            columns = list(reader.fieldnames or ())
            if set(required) <= set(columns):
                rows = list(reader)
                break
    else:
        names = ",".join(map(repr, required))
        header = path.read_text(encoding="utf-8-sig").partition("\n")[0]
        raise ValueError(f"{kind} CSV must have columns {names}; got {header!r}")
    if repeated := {name for name in columns if columns.count(name) > 1}:
        raise ValueError(
            f"{kind} CSV has two columns with the same name: {sorted(repeated)}. "
            "Give each column its own name"
        )
    for row in rows:
        # DictReader puts the cells beyond the header under None.
        if None in row:
            raise ValueError(
                f"{kind} CSV row for {row['value']!r} has too many cells. "
                "Quote a cell that holds a comma"
            )
        if missing := [name for name in required if row[name] is None]:
            raise ValueError(
                f"{kind} CSV row for {row['value']!r} has no cell for {missing[0]!r}"
            )
    return CsvTable(
        columns,
        [{name: cell or "" for name, cell in row.items()} for row in rows],
        delimiter,
    )


def write_csv_table(path: Path, table: CsvTable) -> None:
    """Write a file that Excel reads with its accents, as UTF-8 with a byte order mark.

    The file at *path* stays as it was if the write fails.
    """
    target = path.resolve()
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        unfinished = Path(folder) / target.name
        with unfinished.open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.DictWriter(
                fh, table.columns, delimiter=table.delimiter, restval=""
            )
            writer.writeheader()
            writer.writerows(table.rows)
        if target.exists():
            shutil.copymode(target, unfinished)
        unfinished.replace(target)
