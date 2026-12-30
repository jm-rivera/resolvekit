"""Repair names that their source has damaged."""

from __future__ import annotations

from pathlib import Path

from resolvekit._core.util.normalization import TextNormalizer
from resolvekit.builder.sqlite.context import connect_sqlite, transaction


def repair_names(database: Path) -> int:
    """Repair the names in *database* and return how many there were.

    Takes out spare spaces, and decodes UTF-8 that was read as Windows-1252, as in
    "mÃ©tal" for "métal".
    """
    normalize = TextNormalizer().normalize
    with connect_sqlite(database, busy_timeout_ms=30000) as conn:
        repaired = [
            (text, normalize(text), value)
            for (value,) in conn.execute(
                "SELECT value FROM names UNION SELECT canonical_name FROM entities"
            )
            if (text := _repaired(value)) != value
        ]
        with transaction(conn):
            conn.executemany(
                "UPDATE OR REPLACE names SET value = ?, value_norm = ? WHERE value = ?",
                repaired,
            )
            conn.executemany(
                "UPDATE entities SET canonical_name = ?, canonical_name_norm = ? "
                "WHERE canonical_name = ?",
                repaired,
            )
    return len(repaired)


def _repaired(name: str) -> str:
    name = " ".join(name.split())
    if name.isascii():
        return name
    try:
        return name.encode("cp1252").decode("utf-8")
    except UnicodeError:
        return name
