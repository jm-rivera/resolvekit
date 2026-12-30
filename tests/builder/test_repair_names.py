"""Tests for the repair of damaged names."""

import sqlite3
from contextlib import closing
from pathlib import Path

from resolvekit.builder.sqlite import ensure_sqlite_schema
from resolvekit.builder.sqlite.repair import repair_names

_NAMES = {
    "a": ("A.P. MÃ\N{CEDILLA}ller", "A.P. Møller"),
    "b": ("Health  and Social\N{NO-BREAK SPACE}Care ", "Health and Social Care"),
    "c": ("São Tomé", "São Tomé"),
    "d": ("NÃO", "NÃO"),
    "e": ("Łódź Ã©", "Łódź Ã©"),
}


def test_names_lose_spare_spaces_and_wrong_decoding(tmp_path: Path) -> None:
    database = tmp_path / "names.sqlite"
    ensure_sqlite_schema(database)
    with closing(sqlite3.connect(database)) as db, db:
        for key, (name, _) in _NAMES.items():
            db.execute(
                "INSERT INTO entities VALUES (?, 'org.x', ?, ?, NULL, NULL, '{}')",
                (key, name, name.casefold()),
            )
            db.execute(
                "INSERT INTO names VALUES (?, 'canonical', ?, ?, 'en', '', 1)",
                (key, name, name.casefold()),
            )

    assert repair_names(database) == 2
    assert repair_names(database) == 0
    with closing(sqlite3.connect(database)) as db:
        repaired = {key: name for key, (_, name) in _NAMES.items()}
        assert dict(db.execute("SELECT entity_id, canonical_name FROM entities")) == (
            repaired
        )
        assert dict(db.execute("SELECT entity_id, value FROM names")) == repaired
        assert db.execute(
            "SELECT value_norm FROM names WHERE entity_id = 'a'"
        ).fetchall() == [("a.p. møller",)]
