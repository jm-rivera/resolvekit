"""Databases held in memory that several connections of one process can read."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from functools import cache, cached_property
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from resolvekit._core.sqlite_snapshot import SQLiteSnapshot

# Larger databases stay in files, so that they do not fill the memory of each worker.
# resolvekit's own modules take 9 MB together.
_MEMORY_MAX_BYTES = 64 * 1024 * 1024

# Earlier versions give each connection a database of its own.
_SHARED_MEMORY_SQLITE = (3, 36)


def fits_in_memory(size_bytes: int) -> bool:
    """Whether databases of this total size are read from memory."""
    return size_bytes <= _MEMORY_MAX_BYTES


@cache
def memory_available() -> bool:
    """Whether this SQLite can share a database in memory between connections."""
    try:
        MemoryDatabase().close()
    except sqlite3.OperationalError:
        return False
    return True


class MemoryDatabase:
    """A database in memory, kept until ``close``.

    A store reads it as it reads a ``SQLiteSnapshot``, once ``connection`` has filled
    it. Nothing outside the process can change it. A forked child has a copy.

    Raises:
        sqlite3.OperationalError: SQLite is too old, or was built without this.
    """

    def __init__(self) -> None:
        if sqlite3.sqlite_version_info < _SHARED_MEMORY_SQLITE:
            raise sqlite3.OperationalError(
                "Databases in memory need SQLite 3.36 or later"
            )
        # Connections share a database if its name starts with a slash.
        name = f"file:/resolvekit-{uuid4().hex}?vfs=memdb"
        self.uri = f"{name}&mode=ro&immutable=1"
        self._file_digest: str | None = None
        # SQLite frees the database when its last connection closes. The last
        # reader of a store may close this one, on any thread.
        self.connection = sqlite3.connect(name, uri=True, check_same_thread=False)

    @classmethod
    def copy_of(cls, snapshot: SQLiteSnapshot) -> MemoryDatabase:
        """Copy a verified file.

        Raises:
            ValueError: The file changed after it was verified, or during the copy.
        """
        database = cls()
        try:
            snapshot.assert_unchanged()
            with closing(sqlite3.connect(snapshot.uri, uri=True)) as source:
                source.backup(database.connection)
            snapshot.assert_unchanged()
        except BaseException:
            database.close()
            raise
        database._file_digest = snapshot.digest
        return database

    @cached_property
    def digest(self) -> str:
        """SHA-256 of the copied file, or of the file that this database would be."""
        if self._file_digest is not None:
            return self._file_digest
        return hashlib.sha256(self.connection.serialize()).hexdigest()

    def assert_unchanged(self) -> None:
        """Do nothing, because no other process can reach the database."""

    def close(self) -> None:
        self.connection.close()
