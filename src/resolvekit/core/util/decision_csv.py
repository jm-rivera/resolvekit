"""Read and write the CSV files that people edit in a spreadsheet."""

from __future__ import annotations

import csv
import shutil
import tempfile
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import NamedTuple


class CsvTable(NamedTuple):
    """The columns, rows and delimiter of a CSV file.

    ``numbers`` holds the number that a spreadsheet shows beside each row that was read.
    """

    columns: list[str]
    rows: list[dict[str, str]]
    delimiter: str
    numbers: Sequence[int] = ()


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
            reader = csv.reader(fh, delimiter=delimiter)
            columns = next(reader, [])
            if set(required) <= set(columns):
                # An empty line has no cells.
                found = {n: cells for n, cells in enumerate(reader, start=2) if cells}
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
    rows = []
    for number, cells in found.items():
        row = dict(zip(columns, cells, strict=False))
        if len(cells) > len(columns):
            raise ValueError(
                f"{kind} CSV row {number} has too many cells. "
                "Quote a cell that holds a comma"
            )
        if missing := [name for name in required if name not in row]:
            raise ValueError(f"{kind} CSV row {number} has no cell for {missing[0]!r}")
        rows.append(dict.fromkeys(columns, "") | row)
    return CsvTable(columns, rows, delimiter, tuple(found))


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
