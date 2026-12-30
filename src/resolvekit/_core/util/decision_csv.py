"""Read and write the CSV files that people edit in a spreadsheet."""

from __future__ import annotations

import csv
import shutil
import tempfile
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

# A spreadsheet saves with semicolons where the comma is the decimal mark, and a copied
# table has tabs.
SEPARATORS = (",", ";", "\t")


class CsvTable(NamedTuple):
    """The columns, rows and delimiter of a CSV file.

    ``numbers`` holds the number that a spreadsheet shows beside each row that was read.
    """

    columns: list[str]
    rows: list[dict[str, str]]
    delimiter: str
    numbers: Sequence[int] = ()


@contextmanager
def refuse_other_encodings(path: Path) -> Iterator[None]:
    """Raise ``ValueError`` with the name of the file if it is not UTF-8."""
    try:
        yield
    except UnicodeDecodeError as error:
        message = f"{path.name}: the file is not UTF-8. Save it again as UTF-8"
        if path.suffix.lower() == ".csv":
            message += "; in Excel, choose the file type 'CSV UTF-8 (Comma delimited)'"
        raise ValueError(message) from error


def read_csv_table(
    path: Path,
    *,
    kind: str,
    required: Collection[str],
    spell: Callable[[list[str]], list[str]],
) -> CsvTable:
    """Read a UTF-8 file, with or without a byte order mark.

    Commas, semicolons or tabs may separate the columns. Cells missing at the end of
    a row are empty.

    Args:
        path: File to read.
        kind: What the file holds, for the error, such as ``"review"``.
        required: Columns that the file must have.
        spell: Returns the header with the names of the format as the format writes
            them.

    Raises:
        ValueError: The file is not UTF-8, a required column is missing, two columns
            have one name, or a row has more cells than the header.
    """
    with refuse_other_encodings(path):
        return _read(path, kind, required, spell)


def _read(
    path: Path,
    kind: str,
    required: Collection[str],
    spell: Callable[[list[str]], list[str]],
) -> CsvTable:
    for delimiter in SEPARATORS:
        with path.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.reader(fh, delimiter=delimiter)
            columns = spell(next(reader, []))
            if set(required) <= set(columns):
                # An empty line has no cells.
                found = {n: cells for n, cells in enumerate(reader, start=2) if cells}
                break
    else:
        names = ",".join(map(repr, required))
        header = path.read_text(encoding="utf-8-sig").partition("\n")[0]
        raise ValueError(f"{kind} CSV must have columns {names}; got {header!r}")
    width = len(columns)
    # A spreadsheet saves columns at the end that once held something.
    while not columns[-1].strip() and not any(
        "".join(cells[len(columns) - 1 :]).strip() for cells in found.values()
    ):
        columns.pop()
    if repeated := {name for name in columns if columns.count(name) > 1}:
        raise ValueError(
            f"{kind} CSV has two columns with the same name: {sorted(repeated)}. "
            "Give each column its own name"
        )
    rows = []
    for number, cells in found.items():
        row = dict(zip(columns, cells, strict=False))
        if len(cells) > width:
            raise ValueError(
                f"{kind} CSV row {number} has too many cells. "
                "Quote a cell that holds a separator"
            )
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
