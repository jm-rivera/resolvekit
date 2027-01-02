"""Composed SQLite store for same-domain base-module composition.

On a cache miss the composed DB is built in a staging directory inside the cache
and renamed into place. On a cache hit the pre-built file is opened directly. A
composed DB that no cache can hold is built in memory, or in the temporary directory
if it is large.

The composed DB holds the rows of the packs in a smaller layout than theirs: see
``_create_tables``.

Cache entries are keyed by the version of SQLite and by verified source content in
canonical module order.
A cache-format version keeps older entries available for rollback.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import math
import os
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Mapping
from contextlib import closing, suppress
from pathlib import Path
from typing import Self, override
from uuid import uuid4

from resolvekit._core.config import get_cache_dir
from resolvekit._core.datapack import LoadedDataPack, retained_composition_cache
from resolvekit._core.entity_types import has_type
from resolvekit._core.errors import ModuleConflictError
from resolvekit._core.remote import remove_abandoned
from resolvekit._core.sqlite_snapshot import FileState, SQLiteSnapshot
from resolvekit._core.store.memory_database import MemoryDatabase, fits_in_memory
from resolvekit._core.store.name_index import rebuild_name_index
from resolvekit._core.store.name_source import NameSource, PackNames
from resolvekit._core.store.sqlite import (
    AttributeColumns,
    SQLiteEntityStore,
    SQLiteTuning,
    attribute_columns,
)
from resolvekit._core.store.sqlite_helpers import attached_db, connect_sqlite
from resolvekit._shared.build.schema import SCHEMA_SQL

logger = logging.getLogger(__name__)

# Bump this when composition logic or schema changes incompatibly.
CACHE_FORMAT_VERSION = "10"

_COMPOSED_SUBDIR = "composed"

# Between the cache key and the random part of a staging directory's name.
_STAGE_INFIX = ".tmp."


# The order that the omitted idx_relations_entity gives.
_RELATION_ORDER = "ORDER BY entity_id, relation_type, rowid"

# The composed layout holds the fields of shipped and user rows in the same columns.
_ATTRIBUTE_COLUMNS = AttributeColumns("attrs_json", "prominence", "country_code")


class _ComposedSQLiteEntityStore(SQLiteEntityStore):
    """SQLite store over a database that ``_fill`` wrote."""

    _relation_order = _RELATION_ORDER
    _attribute_columns = _ATTRIBUTE_COLUMNS

    @override
    def ids_with_other_type(
        self, entity_ids: set[str] | None, types: frozenset[str]
    ) -> set[str]:
        if entity_ids is None:
            with self._connection() as conn:
                rows = conn.execute(
                    "SELECT entity_id, entity_type FROM other_types"
                ).fetchall()
        else:
            rows = self._read_rows("other_types", "entity_type", entity_ids)
        return {entity_id for entity_id, kind in rows if has_type(kind, types)}


class PersistentSQLiteEntityStore(_ComposedSQLiteEntityStore):
    """SQLite store backed by a cache file that must NOT be deleted on close.

    Used for composed-DB cache hits so the cached file persists for the next
    process.
    """

    def __init__(
        self,
        db_path: Path,
        *,
        snapshot: SQLiteSnapshot,
        code_systems: frozenset[str] | None = None,
        tuning: SQLiteTuning | None = None,
        shipped: bool = False,
    ) -> None:
        super().__init__(db_path, shipped=shipped, tuning=tuning, snapshot=snapshot)
        # No index of the composed layout starts with the system, so listing the
        # systems reads the whole codes table.
        self._snapshot_code_systems = code_systems


class MemorySQLiteEntityStore(_ComposedSQLiteEntityStore):
    """SQLite store over a composed database in memory, which it owns."""


class _StageLock:
    """Marks a staging directory as in use until ``release`` or process death.

    SQLite holds the lock on an empty file beside the directory, so that the
    directory can still be renamed on Windows.
    """

    def __init__(self, stage: Path) -> None:
        self._path = self.path_for(stage)
        self._path.touch()
        # The last reader of a store may release it, on any thread.
        self._conn = sqlite3.connect(self._path, timeout=5, check_same_thread=False)
        # A file system without locks refuses. Clean-up cannot lock there either,
        # and leaves the directory alone.
        with suppress(sqlite3.OperationalError):
            self._conn.execute("BEGIN IMMEDIATE")

    @staticmethod
    def path_for(stage: Path) -> Path:
        return stage.with_name(f"{stage.name}.lock")

    @classmethod
    def is_held(cls, stage: Path) -> bool:
        path = cls.path_for(stage)
        if not path.exists():
            return False
        try:
            with closing(sqlite3.connect(path, timeout=0)) as conn:
                conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            return True
        return False

    def release(self) -> None:
        self._conn.close()
        with suppress(OSError):
            self._path.unlink()


def _discard(directory: Path, lock: _StageLock | None) -> None:
    shutil.rmtree(directory, ignore_errors=True)
    if lock is not None:
        lock.release()


class TemporarySQLiteEntityStore(_ComposedSQLiteEntityStore):
    """SQLite store that owns and removes a temporary backing directory."""

    def __init__(
        self,
        db_path: Path,
        *,
        temp_dir: str | Path,
        tuning: SQLiteTuning | None = None,
        lock: _StageLock | None = None,
        shipped: bool = False,
    ) -> None:
        super().__init__(
            db_path,
            shipped=shipped,
            tuning=tuning,
            snapshot=SQLiteSnapshot.capture(Path(db_path)),
        )
        # On Windows the last SQLite handle must close before removing files.
        # Do not capture the store, which the pool finalizer would then retain.
        directory = Path(temp_dir)
        self.on_drained(lambda: _discard(directory, lock))


def _in_copy_order(loaded_packs: list[LoadedDataPack]) -> list[LoadedDataPack]:
    """Return the packs in the order in which a composed database reads them.

    A fixed order makes cold builds equivalent, because insertion order affects FTS
    ties. A module of the user comes after resolvekit's, so that each ID it shares
    with them is an error.
    """
    return sorted(loaded_packs, key=lambda pack: (not pack.is_shipped, pack.module_id))


def _index_of(pack: LoadedDataPack) -> Path | bytes | None:
    """Return the prepared index of a pack, from memory if the loader holds it."""
    path = pack.artifact_path("names")
    return path and (pack.verified_artifact("names").content or path)


def _name_source(domain: str, loaded_packs: list[LoadedDataPack]) -> NameSource:
    """Return the packs of a store for the index of its names."""
    cache = retained_composition_cache()
    cache_dir = cache if isinstance(cache, Path) else get_cache_dir()
    # A single pack of the user is on disk only where the user put it.
    is_kept = cache != "memory" and (
        len(loaded_packs) > 1
        or loaded_packs[0].is_shipped
        or loaded_packs[0].base_path.is_relative_to(cache_dir)
    )
    return NameSource(
        domain=domain,
        key=_compose_cache_key(domain, loaded_packs),
        packs=tuple(
            PackNames(
                module_id=pack.module_id,
                digest=pack.sqlite_snapshot.digest,
                index=_index_of(pack),
            )
            for pack in _in_copy_order(loaded_packs)
        ),
        cache_dir=cache_dir / "names" if is_kept else None,
    )


def _compose_cache_key(domain: str, loaded_packs: list[LoadedDataPack]) -> str:
    """Key the physical composition by SQLite version and content in copy order.

    A shipped pack and a user's pack with the same content are copied differently.
    """
    ordered = sorted(loaded_packs, key=lambda pack: pack.module_id)
    payload = json.dumps(
        {
            "domain": domain,
            "version": CACHE_FORMAT_VERSION,
            # Each version of SQLite writes other bytes, which a snapshot compares.
            "sqlite": sqlite3.sqlite_version,
            "packs": [pack.content.model_dump(mode="json") for pack in ordered],
            "shipped": [pack.is_shipped for pack in ordered],
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _composed_cache_dir() -> Path:
    """Return the directory where composed DBs are cached."""
    return get_cache_dir() / _COMPOSED_SUBDIR


def _cache_path_for_key(cache_key: str) -> Path:
    """Return the canonical cache file path for a given cache key."""
    retained = retained_composition_cache()
    root = retained if isinstance(retained, Path) else _composed_cache_dir()
    return root / cache_key / "entities.sqlite"


def _cached_entry(
    cache_path: Path,
) -> tuple[SQLiteSnapshot, frozenset[str] | None] | None:
    """Distinguish a missing or corrupt entry from a transient open failure.

    The manifest records the file state it was written for. While that state
    holds, its digest is trusted without reading the database.

    Returns:
        The verified database and its code systems, which are ``None`` when the
        manifest does not list them.
    """
    try:
        manifest = json.loads(
            cache_path.with_name("cache.json").read_text(encoding="utf-8")
        )
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(manifest, dict) or manifest.get("key") != cache_path.parent.name:
        return None
    recorded = manifest.get("sqlite")
    recorded_state = manifest.get("state")

    def manifest_digest(path: Path, state: FileState) -> str | None:
        if isinstance(recorded, str) and recorded_state == [list(state[0]), state[1]]:
            return recorded
        return None

    try:
        snapshot = SQLiteSnapshot.capture(cache_path, known_digest=manifest_digest)
    except FileNotFoundError:
        return None
    if snapshot.digest != recorded:
        return None
    systems = manifest.get("code_systems")
    listed = []
    if isinstance(systems, list):
        listed = [system for system in systems if isinstance(system, str)]
    # Without a valid list, the store reads the systems from the database.
    return snapshot, frozenset(listed) if listed == systems else None


def _try_open_cached(
    cache_path: Path,
    *,
    tuning: SQLiteTuning | None,
    shipped: bool,
) -> PersistentSQLiteEntityStore | None:
    if not cache_path.parent.exists():
        return None
    try:
        entry = _cached_entry(cache_path)
        if entry is None:
            return None
        snapshot, code_systems = entry
        return PersistentSQLiteEntityStore(
            cache_path,
            shipped=shipped,
            tuning=tuning,
            snapshot=snapshot,
            code_systems=code_systems,
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.debug("Ignoring invalid composition cache at %s: %s", cache_path, exc)
        return None


# Nothing else reads the database before it is complete, and a failed build deletes
# it. It needs no journal then, and no rollback either.
_BUILD_PRAGMAS = (
    "PRAGMA journal_mode=OFF",
    "PRAGMA synchronous=OFF",
    "PRAGMA cache_size=-64000",
)

# Indexes of the packs that a composed database does not repeat. Its codes have an
# index of their own, and the primary key serves the relations of an entity.
_OMITTED_INDEXES = frozenset(
    {"idx_codes_lookup", "idx_codes_value_norm", "idx_relations_entity"}
)
_CODES_INDEX_SQL = "CREATE INDEX idx_codes_value ON codes(value_norm, system)"


# SQLite looks for an attached database where the main one is, which may be memory.
_FILE_VFS = "win32" if os.name == "nt" else "unix"


def _build_composed_db(
    directory: Path,
    *,
    domain: str,
    loaded_packs: list[LoadedDataPack],
) -> tuple[Path, list[str]]:
    """Build the composed SQLite DB in *directory*, which is empty.

    Args:
        directory: Absolute path. The caller removes it, also after an error.
        domain: Domain of the packs, for error messages.
        loaded_packs: Packs to copy.

    Returns:
        The database and its code systems.

    Raises:
        ModuleConflictError: A pack of the user shares an entity ID with another.
    """
    db_path = directory / "entities.sqlite"
    # Only this connection uses the file. Without locks it can also be built on
    # a network file system that has none.
    with connect_sqlite(
        f"{db_path.as_uri()}?nolock=1",
        busy_timeout_ms=30000,
        pragmas=_BUILD_PRAGMAS,
        uri=True,
    ) as conn:
        return db_path, _fill(conn, domain=domain, loaded_packs=loaded_packs)


def _fill(
    conn: sqlite3.Connection, *, domain: str, loaded_packs: list[LoadedDataPack]
) -> list[str]:
    """Copy the packs into the empty main database, and return its code systems.

    resolvekit's own modules can hold the same place, such as a city that is also an
    administrative area. The record of the first module by ID is kept, and the table
    ``other_types`` has the type of the others.
    """
    ordered = _in_copy_order(loaded_packs)
    indexes = _create_tables(conn)
    # An empty name opens a temporary database, deleted when detached.
    with attached_db(conn, alias="staging", db_path=""):
        conn.execute("CREATE TABLE staging.codes AS SELECT * FROM main.codes LIMIT 0")
        for i, loaded in enumerate(ordered):
            loaded.assert_unchanged()
            source = f"{loaded.sqlite_snapshot.uri}&vfs={_FILE_VFS}"
            with attached_db(conn, alias="src", db_path=source):
                # DETACH cannot release a source while a transaction uses it.
                conn.execute("BEGIN")
                try:
                    _copy_entities(conn, shipped=loaded.is_shipped)
                except sqlite3.IntegrityError as exc:
                    raise _conflict(domain, ordered[:i], loaded) from exc
                conn.execute(
                    "INSERT OR IGNORE INTO other_types SELECT entity_id, other.entity_type"
                    " FROM src.entities other JOIN main.entities kept USING (entity_id)"
                    " WHERE other.entity_type <> kept.entity_type"
                )
                _copy_table(conn, table="names", conflict_clause="OR IGNORE")
                _copy_table(conn, table="codes", target="staging")
                _copy_table(conn, table="relations", conflict_clause="OR IGNORE")
                conn.commit()
        # Rows added in key order leave fuller pages. The last of two codes
        # with the same key wins.
        conn.execute("BEGIN")
        conn.execute(
            "INSERT OR REPLACE INTO main.codes SELECT * FROM staging.codes"
            " ORDER BY entity_id, system, rowid"
        )
        conn.commit()
    conn.execute("BEGIN")
    for sql in indexes:
        conn.execute(sql)
    rebuild_name_index(conn)
    # A rebuild leaves the index in several parts, and each search reads them all.
    conn.execute("INSERT INTO names_fts(names_fts) VALUES('optimize')")
    conn.commit()
    systems = conn.execute("SELECT DISTINCT system FROM codes ORDER BY system")
    return [system for (system,) in systems]


# Windows refuses to rename a directory while any file in it is open. A peer
# that is checking the entry holds its files for a few milliseconds.
_RENAME_ATTEMPTS = 20
_RENAME_RETRY_SECONDS = 0.05


def _rename_entry(directory: Path, backup: Path) -> None:
    for attempt in range(_RENAME_ATTEMPTS):
        try:
            directory.rename(backup)
            return
        except PermissionError:
            if attempt == _RENAME_ATTEMPTS - 1:
                raise
            time.sleep(_RENAME_RETRY_SECONDS)


def _quarantine_corrupt_entry(cache_path: Path) -> None:
    """Make room for a rebuild without displacing another publisher's valid entry."""
    directory = cache_path.parent
    if directory.is_symlink() or cache_path.is_symlink():
        return
    # SQLite releases the advisory write lock even on process death. Keep the
    # empty file separate from the directory being moved. Never wait for a peer.
    with closing(
        sqlite3.connect(directory.with_suffix(".repair-lock"), timeout=0)
    ) as lock:
        lock.execute("BEGIN IMMEDIATE")
        # The previous publisher may have finished while we built the replacement.
        # Only move a confirmed invalid, inactive cache. Preserve it for inspection.
        # A file where the entry directory belongs is invalid too.
        if not directory.exists():
            return
        if directory.is_dir():
            if any(
                sidecar.stat().st_size
                for sidecar in directory.glob("entities.sqlite-*")
            ):
                return
            try:
                if _cached_entry(cache_path) is not None:
                    return
            except ValueError:
                return  # Snapshot changed during verification.
        backup = directory.with_suffix(f".invalid-{uuid4().hex}")
        _rename_entry(directory, backup)
        logger.warning("Moved corrupt composition cache to %s", backup)


def _publish(
    staged_db: Path,
    code_systems: list[str],
    cache_path: Path,
    loaded_packs: list[LoadedDataPack],
) -> None:
    """Rename a complete build into place, unless a valid or busy entry is there."""
    snapshot = SQLiteSnapshot.capture(staged_db)
    # Renaming the staging directory keeps the database's own generation.
    manifest = {
        "key": cache_path.parent.name,
        "sqlite": snapshot.digest,
        "state": snapshot.state,
        "code_systems": code_systems,
    }
    staged_db.with_name("cache.json").write_text(json.dumps(manifest), encoding="utf-8")
    for pack in loaded_packs:
        pack.assert_unchanged()
    if os.path.lexists(cache_path.parent):
        try:
            _quarantine_corrupt_entry(cache_path)
        except sqlite3.Error as exc:
            logger.debug("Composition repair unavailable: %s", exc)
            return
    # An entry that is still there makes this fail.
    os.replace(staged_db.parent, cache_path.parent)


def _open_temporary(
    db_path: Path,
    loaded_packs: list[LoadedDataPack],
    *,
    tuning: SQLiteTuning | None,
    lock: _StageLock | None = None,
) -> TemporarySQLiteEntityStore:
    """Serve *db_path* from its directory, which the store removes when it closes."""
    for pack in loaded_packs:
        pack.assert_unchanged()
    return TemporarySQLiteEntityStore(
        db_path,
        shipped=_holds_shipped_rows(loaded_packs),
        temp_dir=db_path.parent,
        tuning=tuning,
        lock=lock,
    )


def _compose_in_cache(
    cache_path: Path,
    *,
    domain: str,
    loaded_packs: list[LoadedDataPack],
    tuning: SQLiteTuning | None,
) -> SQLiteEntityStore | None:
    """Build in the cache directory and publish the result.

    Returns:
        The published store. When the build cannot take its place in the cache, a
        temporary store that serves it from the staging directory. ``None`` when
        the cache cannot hold the build.
    """
    root = cache_path.parent.parent
    prefix = f"{cache_path.parent.name}{_STAGE_INFIX}"
    try:
        root.mkdir(parents=True, exist_ok=True)
        # Made with the normal umask, unlike mkdtemp(), because it becomes the entry
        # and other users may share the cache.
        stage = (root / f"{prefix}{uuid4().hex}").absolute()
        stage.mkdir()
    except OSError as exc:
        logger.debug("Cannot build a composition in %s: %s", root, exc)
        return None
    lock: _StageLock | None = None
    temporary: TemporarySQLiteEntityStore | None = None
    try:
        try:
            # Taken first, because a full disk may leave no room for the file later.
            lock = _StageLock(stage)
            staged_db, code_systems = _build_composed_db(
                stage, domain=domain, loaded_packs=loaded_packs
            )
        except (OSError, sqlite3.OperationalError) as exc:
            logger.debug("Cannot build a composition in %s: %s", root, exc)
            return None
        try:
            _publish(staged_db, code_systems, cache_path, loaded_packs)
        except OSError as exc:
            logger.debug("Cannot publish a composition to %s: %s", cache_path, exc)
        cached = _open_cached(cache_path, loaded_packs, tuning=tuning)
        if cached is not None or not staged_db.exists():
            return cached
        temporary = _open_temporary(staged_db, loaded_packs, tuning=tuning, lock=lock)
        return temporary
    finally:
        if temporary is None:
            _discard(stage, lock)


def _compose_in_memory(
    *,
    domain: str,
    loaded_packs: list[LoadedDataPack],
    tuning: SQLiteTuning | None,
) -> MemorySQLiteEntityStore:
    database = MemoryDatabase()
    try:
        # The build sorts, and a read-only container has no place for a file.
        for pragma in (*_BUILD_PRAGMAS, "PRAGMA temp_store=MEMORY"):
            database.connection.execute(pragma)
        _fill(database.connection, domain=domain, loaded_packs=loaded_packs)
        # The stores read through connections of their own.
        database.connection.execute("PRAGMA shrink_memory")
        for pack in loaded_packs:
            pack.assert_unchanged()
        return MemorySQLiteEntityStore(
            Path(":memory:"),
            shipped=_holds_shipped_rows(loaded_packs),
            tuning=tuning,
            snapshot=database,
        )
    except BaseException:
        database.close()
        raise


class TemporarySpaceError(OSError):
    """The temporary directory is missing, read-only or full."""

    def __init__(self, error: Exception, needed_bytes: int) -> None:
        megabytes = max(1, math.ceil(needed_bytes / 1_000_000))
        super().__init__(
            f"Opening this data needs about {megabytes} MB in a writable temporary"
            f" directory. Set TMPDIR to one with that space: {error}"
        )
        self.error = error
        self.needed_bytes = needed_bytes

    def __reduce__(self) -> tuple[type[Self], tuple[Exception, int]]:
        # OSError would pass the message alone, and a worker process could not raise it.
        return type(self), (self.error, self.needed_bytes)


_NO_ROOM = frozenset({errno.ENOSPC, errno.EDQUOT, errno.EROFS})
_NO_ROOM_SQLITE = frozenset(
    {
        sqlite3.SQLITE_FULL,
        sqlite3.SQLITE_CANTOPEN,
        sqlite3.SQLITE_READONLY,
        sqlite3.SQLITE_IOERR,
    }
)


def is_write_failure(error: OSError | sqlite3.OperationalError) -> bool:
    """Whether the directory written to is at fault, given that all input can be read."""
    if isinstance(error, OSError):
        return error.errno in _NO_ROOM
    # The low byte is the primary code. An error of the sqlite3 module has none.
    return getattr(error, "sqlite_errorcode", 0) & 0xFF in _NO_ROOM_SQLITE


def _can_read(loaded_packs: list[LoadedDataPack]) -> bool:
    try:
        for pack in loaded_packs:
            with pack.sqlite_snapshot.path.open("rb"):
                pass
    except OSError:
        return False
    return True


def _compose_in_temporary_directory(
    *,
    domain: str,
    loaded_packs: list[LoadedDataPack],
    tuning: SQLiteTuning | None,
) -> TemporarySQLiteEntityStore:
    # The build also sorts in the temporary directory.
    needed = 2 * _source_bytes(loaded_packs)
    try:
        directory = Path(tempfile.mkdtemp(prefix=f"resolvekit-{domain}-")).absolute()
    except OSError as exc:
        raise TemporarySpaceError(exc, needed) from exc
    try:
        db_path, _ = _build_composed_db(
            directory, domain=domain, loaded_packs=loaded_packs
        )
        return _open_temporary(db_path, loaded_packs, tuning=tuning)
    except (OSError, sqlite3.OperationalError) as exc:
        _discard(directory, None)
        if not is_write_failure(exc) or not _can_read(loaded_packs):
            raise
        raise TemporarySpaceError(exc, needed) from exc
    except BaseException:
        _discard(directory, None)
        raise


def _compose_without_cache(
    *,
    domain: str,
    loaded_packs: list[LoadedDataPack],
    tuning: SQLiteTuning | None,
) -> SQLiteEntityStore:
    if fits_in_memory(_source_bytes(loaded_packs)):
        try:
            return _compose_in_memory(
                domain=domain, loaded_packs=loaded_packs, tuning=tuning
            )
        except sqlite3.OperationalError as exc:
            logger.debug("Cannot compose in memory: %s", exc)
    return _compose_in_temporary_directory(
        domain=domain, loaded_packs=loaded_packs, tuning=tuning
    )


def _remove_abandoned_builds(root: Path) -> None:
    """Delete staging directories that killed processes left behind."""
    remove_abandoned(
        path
        for path in root.glob(f"*{_STAGE_INFIX}*")
        if path.is_dir() and not _StageLock.is_held(path)
    )
    for lock in root.glob(f"*{_STAGE_INFIX}*.lock"):
        if not lock.with_suffix("").exists():
            with suppress(OSError):
                lock.unlink()


def _open_cached(
    cache_path: Path,
    loaded_packs: list[LoadedDataPack],
    *,
    tuning: SQLiteTuning | None,
) -> PersistentSQLiteEntityStore | None:
    """Open a valid cache entry whose sources have not changed since."""
    cached = _try_open_cached(
        cache_path, tuning=tuning, shipped=_holds_shipped_rows(loaded_packs)
    )
    if cached is None:
        return None
    try:
        for pack in loaded_packs:
            pack.assert_unchanged()
    except BaseException:
        cached.close()
        raise
    return cached


def _source_bytes(loaded_packs: list[LoadedDataPack]) -> int:
    return sum(pack.sqlite_snapshot.size_bytes for pack in loaded_packs)


def _holds_shipped_rows(loaded_packs: list[LoadedDataPack]) -> bool:
    return any(pack.is_shipped for pack in loaded_packs)


def open_pack_store(
    loaded: LoadedDataPack, tuning: SQLiteTuning | None = None
) -> SQLiteEntityStore:
    """Open one pack in its own layout.

    An open that keeps its databases in memory copies a pack that fits there, so a
    later change to the file has no effect on the answers.
    """
    loaded.assert_unchanged()
    snapshot: SQLiteSnapshot | MemoryDatabase = loaded.sqlite_snapshot
    if retained_composition_cache() == "memory" and fits_in_memory(
        _source_bytes([loaded])
    ):
        snapshot = MemoryDatabase.copy_of(loaded.sqlite_snapshot)
    try:
        loaded.assert_unchanged()
        return SQLiteEntityStore(
            loaded.db_path,
            shipped=loaded.is_shipped,
            tuning=tuning,
            snapshot=snapshot,
        )
    except BaseException:
        if isinstance(snapshot, MemoryDatabase):
            snapshot.close()
        raise


def compose_base_module_store(
    *,
    domain: str,
    loaded_packs: list[LoadedDataPack],
    sqlite_tuning: SQLiteTuning | None = None,
) -> SQLiteEntityStore:
    """Compose multiple same-domain base modules into one SQLite store.

    On the first call the composed DB is built in the resolvekit cache directory.
    Later calls with the same source contents and version of SQLite return a
    ``PersistentSQLiteEntityStore`` backed by the cached file. When the cache
    cannot hold the DB, it is built in memory. A DB that is too large for that is
    built in the system temporary directory and removed when the store closes.

    Single-pack shortcut: returns a plain ``SQLiteEntityStore`` without caching
    (no composition needed).

    Raises:
        ValueError: if ``loaded_packs`` is empty or repeats a module ID.
        ModuleConflictError: if a module of the user shares an ``entity_id`` with
            another module (only on a cache miss; a hit implies the build
            previously succeeded).
        TemporarySpaceError: if neither the cache nor the temporary directory can
            hold a DB that is too large for memory.
    """
    if not loaded_packs:
        raise ValueError("loaded_packs must be non-empty")
    if len({pack.module_id for pack in loaded_packs}) != len(loaded_packs):
        raise ValueError("Duplicate module IDs in loaded_packs")

    store = (
        open_pack_store(loaded_packs[0], sqlite_tuning)
        if len(loaded_packs) == 1
        else _compose(domain, loaded_packs, sqlite_tuning)
    )
    store.name_source = _name_source(domain, loaded_packs)
    return store


def _compose(
    domain: str, loaded_packs: list[LoadedDataPack], sqlite_tuning: SQLiteTuning | None
) -> SQLiteEntityStore:
    if retained_composition_cache() == "memory":
        return _compose_without_cache(
            domain=domain, loaded_packs=loaded_packs, tuning=sqlite_tuning
        )

    cache_key = _compose_cache_key(domain, loaded_packs)
    cache_path = _cache_path_for_key(cache_key)

    # Also on a hit. The build that follows a killed one is often the last.
    _remove_abandoned_builds(cache_path.parent.parent)
    cached = _open_cached(cache_path, loaded_packs, tuning=sqlite_tuning)
    if cached is not None:
        return cached

    logger.debug(
        "composed-sqlite cache MISS (key=%s), building %d packs for domain=%s",
        cache_key,
        len(loaded_packs),
        domain,
    )
    store = _compose_in_cache(
        cache_path, domain=domain, loaded_packs=loaded_packs, tuning=sqlite_tuning
    )
    if store is not None:
        return store
    # A source that changed would fail again, so report that instead.
    for pack in loaded_packs:
        pack.assert_unchanged()
    return _compose_without_cache(
        domain=domain, loaded_packs=loaded_packs, tuning=sqlite_tuning
    )


def _create_tables(conn: sqlite3.Connection) -> list[str]:
    """Create the tables without indexes, and return the SQL to create those.

    The tables are those of the packs, except that the full-text index also indexes
    prefixes of one and two characters, codes are stored in the primary key instead
    of beside it, entities have columns for the prominence and country code, and
    ``other_types`` is added.
    Creating an index over all rows is faster than updating it for every row.
    """
    conn.executescript(SCHEMA_SQL)
    conn.execute("ALTER TABLE entities ADD COLUMN prominence REAL")
    conn.execute("ALTER TABLE entities ADD COLUMN country_code TEXT")
    conn.execute(
        "CREATE TABLE other_types (entity_id TEXT, entity_type TEXT,"
        " PRIMARY KEY (entity_id, entity_type)) WITHOUT ROWID"
    )
    indexes = conn.execute(
        "SELECT name, sql FROM sqlite_master"
        " WHERE type = 'index' AND sql IS NOT NULL ORDER BY rowid"
    ).fetchall()
    for name, _ in indexes:
        conn.execute(f'DROP INDEX "{name}"')
    (codes_sql,) = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'codes'"
    ).fetchone()
    conn.execute("DROP TABLE codes")
    conn.execute(f"{codes_sql} WITHOUT ROWID")
    (fts_sql,) = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'names_fts'"
    ).fetchone()
    conn.execute("DROP TABLE names_fts")
    # Without it, a query such as "large m"* reads every term that starts with "m".
    conn.execute(f"{fts_sql.rstrip().removesuffix(')')}, prefix='1 2')")
    kept = [sql for name, sql in indexes if name not in _OMITTED_INDEXES]
    return [*kept, _CODES_INDEX_SQL]


def _conflict(
    domain: str, earlier: list[LoadedDataPack], loaded: LoadedDataPack
) -> ModuleConflictError:
    """Name the first entity IDs that *loaded* shares with an *earlier* pack."""
    # resolvekit's own modules can share an ID, so the first module with it is named.
    overlaps: dict[str, str] = {}
    for other in earlier:
        with (
            connect_sqlite(Path(":memory:"), uri=True) as conn,
            attached_db(conn, alias="src", db_path=loaded.sqlite_snapshot.uri),
            attached_db(conn, alias="other", db_path=other.sqlite_snapshot.uri),
        ):
            rows = conn.execute(
                "SELECT src.entity_id FROM src.entities src"
                " INNER JOIN other.entities other ON other.entity_id = src.entity_id"
                " ORDER BY src.entity_id LIMIT 10"
            ).fetchall()
        for (entity_id,) in rows:
            overlaps.setdefault(entity_id, other.module_id)
    shared = sorted(overlaps)[:10]
    return ModuleConflictError(
        domain=domain,
        left_module_id=overlaps[shared[0]] if shared else loaded.module_id,
        right_module_id=loaded.module_id,
        overlapping_entity_ids=shared,
    )


def _copy_entities(conn: sqlite3.Connection, *, shipped: bool) -> None:
    columns = {
        str(column["name"])
        for column in _table_columns(conn, alias="src", table="entities")
    }
    fields = attribute_columns(columns, shipped=shipped)
    _copy_table(
        conn,
        table="entities",
        conflict_clause="OR IGNORE" if shipped else "",
        expressions=dict(zip(_ATTRIBUTE_COLUMNS, fields, strict=True)),
    )


def _copy_table(
    conn: sqlite3.Connection,
    *,
    table: str,
    target: str = "main",
    conflict_clause: str = "",
    expressions: Mapping[str, str] | None = None,
) -> None:
    """Append a table of the attached pack ``src`` to the same table in *target*.

    Args:
        conn: Connection to the composed database.
        table: Table to copy.
        target: Database that receives the rows.
        conflict_clause: What to do with a row that breaks a constraint.
        expressions: SQL for the columns that are not copied as they are.
    """
    expressions = expressions or {}
    target_columns = _table_columns(conn, alias=target, table=table)
    source_column_names = {
        str(column["name"]) for column in _table_columns(conn, alias="src", table=table)
    }

    column_names = ", ".join(f'"{column["name"]}"' for column in target_columns)
    select_parts = []
    for column in target_columns:
        name = str(column["name"])
        if name in expressions:
            select_parts.append(f'{expressions[name]} AS "{name}"')
        elif name in source_column_names:
            select_parts.append(f'"{name}"')
        else:
            select_parts.append(f'{_default_sql(column)} AS "{name}"')
    select_sql = ", ".join(select_parts)
    conflict_sql = f" {conflict_clause}" if conflict_clause else ""
    conn.execute(
        f'INSERT{conflict_sql} INTO {target}."{table}" ({column_names}) '
        f'SELECT {select_sql} FROM src."{table}"'
    )


def _table_columns(
    conn: sqlite3.Connection,
    *,
    alias: str,
    table: str,
) -> list[dict[str, str | int | None]]:
    rows = conn.execute(f'PRAGMA {alias}.table_info("{table}")').fetchall()
    return [
        {
            "name": row[1],
            "notnull": row[3],
            "default": row[4],
        }
        for row in rows
    ]


def _default_sql(column: dict[str, str | int | None]) -> str:
    if column["default"] is not None:
        return str(column["default"])
    return "NULL"
