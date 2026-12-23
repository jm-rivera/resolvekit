"""Composed SQLite store for same-domain base-module composition.

On a cache miss the composed DB is built as before (ATTACH + INSERT + FTS
rebuild) and written atomically into the cache directory.  On a cache hit the
pre-built file is opened directly — no copy, no FTS rebuild, sub-second
startup.

Cache entries are keyed by verified source content in canonical module order.
A cache-format version keeps older entries available for rollback.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from resolvekit.core.config import get_cache_dir
from resolvekit.core.datapack import LoadedDataPack, retained_composition_cache
from resolvekit.core.errors import ModuleConflictError
from resolvekit.core.sqlite_snapshot import FileGeneration, SQLiteSnapshot
from resolvekit.core.store.sqlite import SQLiteEntityStore, SQLiteTuning
from resolvekit.core.store.sqlite_helpers import (
    attached_db,
    connect_sqlite,
    ensure_sqlite_schema,
)

logger = logging.getLogger(__name__)

# Bump this when composition logic or schema changes incompatibly.
CACHE_FORMAT_VERSION = "4"

# Sub-directory inside the resolvekit cache dir for composed DBs.
_COMPOSED_SUBDIR = "composed"


# ---------------------------------------------------------------------------
# Persistent store (cache hits) — does NOT delete the file on close
# ---------------------------------------------------------------------------


class PersistentSQLiteEntityStore(SQLiteEntityStore):
    """SQLite store backed by a cache file that must NOT be deleted on close.

    Used for composed-DB cache hits so the cached file persists for the next
    process.
    """

    # No extra logic needed beyond the base class — SQLiteEntityStore.close()
    # already just closes connections without touching the file.  The class
    # exists as a distinct type so tests can assert the correct subclass is
    # returned on a hit vs. miss.
    pass


# ---------------------------------------------------------------------------
# Temporary store (cache miss — cleanup on close)
# ---------------------------------------------------------------------------


class TemporarySQLiteEntityStore(SQLiteEntityStore):
    """SQLite store that owns and removes a temporary backing directory."""

    def __init__(
        self,
        db_path: Path,
        *,
        temp_dir: str | Path,
        tuning: SQLiteTuning | None = None,
    ) -> None:
        super().__init__(
            db_path, tuning=tuning, snapshot=SQLiteSnapshot.capture(Path(db_path))
        )
        # On Windows the last SQLite handle must close before removing files.
        # Capture only the path, so the pool finalizer cannot retain the store.
        directory = Path(temp_dir)
        self.on_drained(lambda: shutil.rmtree(directory, ignore_errors=True))


# ---------------------------------------------------------------------------
# Cache key
# ---------------------------------------------------------------------------


def _compose_cache_key(domain: str, loaded_packs: list[LoadedDataPack]) -> str:
    """Key the physical composition by verified content in copy order."""
    ordered = sorted(loaded_packs, key=lambda pack: pack.module_id)
    payload = json.dumps(
        {
            "domain": domain,
            "version": CACHE_FORMAT_VERSION,
            "packs": [pack.content.model_dump(mode="json") for pack in ordered],
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Cache I/O helpers
# ---------------------------------------------------------------------------


def _composed_cache_dir() -> Path:
    """Return the directory where composed DBs are cached."""
    return get_cache_dir() / _COMPOSED_SUBDIR


def _cache_path_for_key(cache_key: str) -> Path:
    """Return the canonical cache file path for a given cache key."""
    root = retained_composition_cache() or _composed_cache_dir()
    return root / cache_key / "entities.sqlite"


def _cached_snapshot(cache_path: Path) -> SQLiteSnapshot | None:
    """Distinguish a missing or corrupt entry from a transient open failure.

    The manifest records the file generation it was written for. While that
    generation holds, its digest is trusted without reading the database.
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
    recorded_generation = manifest.get("generation")

    def manifest_digest(path: Path, generation: FileGeneration) -> str | None:
        if isinstance(recorded, str) and recorded_generation == list(generation):
            return recorded
        return None

    try:
        snapshot = SQLiteSnapshot.capture(cache_path, known_digest=manifest_digest)
    except FileNotFoundError:
        return None
    if snapshot.digest != recorded:
        return None
    return snapshot


def _try_open_cached(
    cache_path: Path,
    *,
    tuning: SQLiteTuning | None,
) -> PersistentSQLiteEntityStore | None:
    if not cache_path.parent.exists():
        return None
    try:
        snapshot = _cached_snapshot(cache_path)
        if snapshot is None:
            return None
        return PersistentSQLiteEntityStore(cache_path, tuning=tuning, snapshot=snapshot)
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

_COPIED_TABLES = (
    ("names", "OR IGNORE"),
    ("codes", "OR REPLACE"),
    ("relations", "OR IGNORE"),
)


def _build_composed_db(
    *,
    domain: str,
    loaded_packs: list[LoadedDataPack],
) -> tuple[Path, str]:
    """Build the composed SQLite DB in a temp dir and return (db_path, temp_dir).

    Raises ``ModuleConflictError`` on overlapping entity IDs.
    ``temp_dir`` must be cleaned up by the caller (via shutil.rmtree or by
    serving from it as a TemporarySQLiteEntityStore).
    """
    temp_dir = tempfile.mkdtemp(prefix=f"resolvekit-{domain}-")
    db_path = Path(temp_dir) / "entities.sqlite"
    try:
        ensure_sqlite_schema(db_path)

        # Match the cache key's module ordering so cold builds are equivalent
        # even when input order differs. Insertion order affects FTS ties.
        ordered = sorted(loaded_packs, key=lambda pack: pack.module_id)
        with connect_sqlite(
            db_path, busy_timeout_ms=30000, pragmas=_BUILD_PRAGMAS, uri=True
        ) as conn:
            indexes = _drop_indexes(conn)
            for i, loaded in enumerate(ordered):
                loaded.assert_unchanged()
                with attached_db(conn, alias="src", db_path=loaded.sqlite_snapshot.uri):
                    # DETACH cannot release a source while a transaction uses it.
                    conn.execute("BEGIN")
                    try:
                        _copy_table(conn, alias="src", table="entities")
                    except sqlite3.IntegrityError as exc:
                        raise _conflict(domain, ordered[:i], loaded) from exc
                    for table, conflict_clause in _COPIED_TABLES:
                        _copy_table(
                            conn,
                            alias="src",
                            table=table,
                            conflict_clause=conflict_clause,
                        )
                    conn.commit()
            conn.execute("BEGIN")
            for sql in indexes:
                conn.execute(sql)
            conn.execute("INSERT INTO names_fts(names_fts) VALUES('rebuild')")
            conn.commit()
        return db_path, temp_dir
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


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
                if _cached_snapshot(cache_path) is not None:
                    return
            except ValueError:
                return  # Snapshot changed during verification.
        backup = directory.with_suffix(f".invalid-{uuid4().hex}")
        _rename_entry(directory, backup)
        logger.warning("Moved corrupt composition cache to %s", backup)


def _write_to_cache_atomically(
    src_db_path: Path,
    cache_path: Path,
    loaded_packs: list[LoadedDataPack],
) -> None:
    """Publish a complete database and manifest together without removing a winner."""
    final_dir = cache_path.parent
    final_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        dir=final_dir.parent, prefix=f"{final_dir.name}.tmp."
    ) as staging:
        staging_dir = Path(staging)
        staged_db = staging_dir / cache_path.name
        shutil.copyfile(src_db_path, staged_db)
        snapshot = SQLiteSnapshot.capture(staged_db)
        # Renaming the staging directory keeps the database's own generation.
        manifest = {
            "key": final_dir.name,
            "sqlite": snapshot.digest,
            "generation": list(snapshot.generation),
        }
        (staging_dir / "cache.json").write_text(json.dumps(manifest), encoding="utf-8")
        for pack in loaded_packs:
            pack.assert_unchanged()
        if os.path.lexists(final_dir):
            try:
                _quarantine_corrupt_entry(cache_path)
            except sqlite3.Error as exc:
                logger.debug("Composition repair unavailable: %s", exc)
                return
        try:
            os.replace(staging_dir, final_dir)
        except OSError:
            if not final_dir.is_dir():
                raise


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def compose_base_module_store(
    *,
    domain: str,
    loaded_packs: list[LoadedDataPack],
    sqlite_tuning: SQLiteTuning | None = None,
) -> SQLiteEntityStore:
    """Compose multiple same-domain base modules into one SQLite store.

    On the first call the composed DB is built (ATTACH + INSERT + FTS rebuild)
    and written into the resolvekit cache directory.  Subsequent calls with the
    same verified source contents return a
    ``PersistentSQLiteEntityStore`` backed by the cached file — no copy, no
    FTS rebuild.

    Single-pack shortcut: returns a plain ``SQLiteEntityStore`` without caching
    (no composition needed).

    Raises:
        ValueError: if ``loaded_packs`` is empty or repeats a module ID.
        ModuleConflictError: if two modules share an ``entity_id`` (only on
            a cache miss; a hit implies the build previously succeeded).
    """
    if not loaded_packs:
        raise ValueError("loaded_packs must be non-empty")
    if len(loaded_packs) == 1:
        loaded = loaded_packs[0]
        loaded.assert_unchanged()
        return SQLiteEntityStore(
            loaded.db_path, tuning=sqlite_tuning, snapshot=loaded.sqlite_snapshot
        )

    if len({pack.module_id for pack in loaded_packs}) != len(loaded_packs):
        raise ValueError("Duplicate module IDs in loaded_packs")

    cache_key = _compose_cache_key(domain, loaded_packs)
    cache_path = _cache_path_for_key(cache_key)

    # --- Cache hit ---
    cached = _try_open_cached(cache_path, tuning=sqlite_tuning)
    if cached is not None:
        try:
            for pack in loaded_packs:
                pack.assert_unchanged()
        except BaseException:
            cached.close()
            raise
        return cached

    # --- Cache miss: build, cache, return ---
    logger.debug(
        "composed-sqlite cache MISS (key=%s), building %d packs for domain=%s",
        cache_key,
        len(loaded_packs),
        domain,
    )
    db_path, temp_dir = _build_composed_db(domain=domain, loaded_packs=loaded_packs)
    try:
        # Write atomically into cache; best-effort — if the cache write fails
        # (e.g. read-only filesystem) we fall back to a temporary store.
        try:
            _write_to_cache_atomically(db_path, cache_path, loaded_packs)
            cached_store = _try_open_cached(cache_path, tuning=sqlite_tuning)
            if cached_store is not None:
                try:
                    for pack in loaded_packs:
                        pack.assert_unchanged()
                except BaseException:
                    cached_store.close()
                    raise
                # Cache write succeeded — clean up the temp dir (we serve
                # from the stable cache path now, not the temp file).
                shutil.rmtree(temp_dir, ignore_errors=True)
                return cached_store
            # Cache write succeeded but open failed — fall through to temp store.
        except OSError as exc:
            logger.debug(
                "composed-sqlite cache write failed (%s), using temp store", exc
            )
        # Fallback: serve from temp dir (original behavior).
        for pack in loaded_packs:
            pack.assert_unchanged()
        return TemporarySQLiteEntityStore(
            db_path, temp_dir=temp_dir, tuning=sqlite_tuning
        )
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _drop_indexes(conn: sqlite3.Connection) -> list[str]:
    """Drop the indexes and return the SQL to create them again, in the same order.

    Creating an index over all rows is faster than updating it for every row.
    SQLite may choose between two indexes by their order.
    """
    indexes = conn.execute(
        "SELECT name, sql FROM sqlite_master"
        " WHERE type = 'index' AND sql IS NOT NULL ORDER BY rowid"
    ).fetchall()
    for name, _ in indexes:
        conn.execute(f'DROP INDEX "{name}"')
    return [sql for _, sql in indexes]


def _conflict(
    domain: str, earlier: list[LoadedDataPack], loaded: LoadedDataPack
) -> ModuleConflictError:
    """Name the first entity IDs that *loaded* shares with an *earlier* pack."""
    overlaps: list[tuple[str, str]] = []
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
        overlaps += [(str(entity_id), other.module_id) for (entity_id,) in rows]
    overlaps.sort()
    return ModuleConflictError(
        domain=domain,
        left_module_id=overlaps[0][1] if overlaps else loaded.module_id,
        right_module_id=loaded.module_id,
        overlapping_entity_ids=[entity_id for entity_id, _ in overlaps[:10]],
    )


def _copy_table(
    conn: sqlite3.Connection,
    *,
    alias: str,
    table: str,
    conflict_clause: str = "",
) -> None:
    target_columns = _table_columns(conn, alias="main", table=table)
    source_column_names = {
        str(column["name"]) for column in _table_columns(conn, alias=alias, table=table)
    }

    column_names = ", ".join(f'"{column["name"]}"' for column in target_columns)
    select_parts = []
    for column in target_columns:
        name = column["name"]
        if name in source_column_names:
            select_parts.append(f'"{name}"')
        else:
            select_parts.append(f'{_default_sql(column)} AS "{name}"')
    select_sql = ", ".join(select_parts)
    conflict_sql = f" {conflict_clause}" if conflict_clause else ""
    conn.execute(
        f'INSERT{conflict_sql} INTO "{table}" ({column_names}) '
        f'SELECT {select_sql} FROM {alias}."{table}"'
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
