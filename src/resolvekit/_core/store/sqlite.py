"""SQLite implementation of EntityStore."""

import contextlib
import functools
import heapq
import itertools
import json
import logging
import math
import re
import sqlite3
import time
import weakref
from bisect import bisect_left
from collections import defaultdict
from collections.abc import (
    Callable,
    Collection,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, NamedTuple, override
from urllib.parse import quote

from resolvekit._core._retrieval_health import record_retrieval_failure
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.linking.exact_code import check_deadline
from resolvekit._core.model import EntityRecord, ReasonCode, RelationRecord
from resolvekit._core.model.entity import plain_attributes
from resolvekit._core.model.query import AttributeValue
from resolvekit._core.sqlite_snapshot import SQLiteSnapshot
from resolvekit._core.store._sqlite_pool import SQLitePool
from resolvekit._core.store.interface import (
    EntityStore,
    SuggestEntity,
)
from resolvekit._core.store.memory_database import MemoryDatabase
from resolvekit._core.store.name_index import WHOLE_NAME
from resolvekit._core.store.name_source import NameSource
from resolvekit._core.store.sqlite_helpers import (
    escape_fts5_query,
    escape_fts5_query_tokens,
)
from resolvekit._core.util.normalization import (
    fold_for_match,
    has_arabic_spellings,
    match_text,
)

logger = logging.getLogger(__name__)

_BULK_CHUNK_SIZE = 500
# For reads of one or two columns. SQLite before 3.32 binds at most 999 values.
_NARROW_CHUNK_SIZE = 900
# From this many IDs on, reading a column of the whole table takes less time.
_SCAN_FROM_IDS = 50_000
_NAME_PAGE_SIZE = 1000
# Calls this small usually ask for one query's candidates, which later stages
# read again, or for the countries of a region. Larger ones would only push those
# out of the cache.
_BULK_CACHED_MAX = 256
_READ_CACHE_SIZE = 4096
# Longer lookup values are rarely repeated and would only hold memory.
_CACHED_VALUE_MAX_LENGTH = 256
_MAX_SCOPED_FTS_WINDOW = 256
# Above this many matching names, reading a suggestion pool's names by entity
# costs less than walking the matches again.
_SUGGEST_MATCH_JOIN_MAX = 2000
_NAME_COLUMNS = "n.value_norm, n.entity_id, n.name_kind, n.value"
# Written against a digit, as in "6أكتوبر", an Arabic word is part of a longer one.
_ARABIC_WORD = "*[\u0600-\u06ff]*"
# A word of the index. A vowel sign of Arabic separates two of them.
_WORD = re.compile(r"[^\W_]+")
_ASCII_ALNUM = re.compile(r"[a-z0-9]", re.IGNORECASE | re.ASCII)
# CROSS JOIN keeps the index as the outer loop.
_MATCHING_NAMES = "names_fts f CROSS JOIN names n ON n.rowid = f.rowid"


@dataclass(frozen=True)
class SQLiteTuning:
    """Per-Resolver SQLite connection tuning parameters.

    Controls connection pool size and per-connection memory budgets.
    One instance is shared across all stores opened by a single Resolver.

    Attributes:
        pool_size: Number of pooled connections per store. One is enough for a
            single thread. More than the default seldom helps, because Python
            runs one thread at a time.
        cache_size_mb: SQLite page cache size of each connection in megabytes
            (``PRAGMA cache_size``).
        mmap_size_mb: Memory-mapped I/O window in megabytes (``PRAGMA mmap_size``).
            Set to 0 to disable mmap entirely (relies on the page cache only).
    """

    pool_size: int = 2
    cache_size_mb: int = 8
    mmap_size_mb: int = 128

    def __post_init__(self) -> None:
        if self.pool_size < 1:
            raise ValueError(f"pool_size must be >= 1, got {self.pool_size}")
        if self.cache_size_mb < 1:
            raise ValueError(f"cache_size_mb must be >= 1, got {self.cache_size_mb}")
        if self.mmap_size_mb < 0:
            raise ValueError(f"mmap_size_mb must be >= 0, got {self.mmap_size_mb}")


# Attributes in resolvekit's own packs that serve matching or the build.
_INTERNAL_ATTRIBUTES = (
    "prominence",
    "country_code",
    "source",
    "source_reference",
    "raw_entity_type",
    "source_class_family",
    "snapshot",
)


class AttributeColumns(NamedTuple):
    """SQL expressions over ``entities`` for three fields of ``EntityRecord``."""

    attributes: str
    prominence: str
    country_code: str


def attribute_columns(columns: Collection[str], *, shipped: bool) -> AttributeColumns:
    """Return the expressions for a pack whose ``entities`` table has *columns*.

    Args:
        columns: Column names. Older packs lack ``attrs_json``.
        shipped: Whether the pack is one of resolvekit's own. Every other pack
            holds the user's attributes, whatever their names.
    """
    if "attrs_json" not in columns:
        return AttributeColumns("NULL", "NULL", "NULL")
    if not shipped:
        return AttributeColumns("attrs_json", "NULL", "NULL")
    # The JSON functions raise an error for malformed text and accept NULL.
    text = "CASE WHEN json_valid(attrs_json) THEN attrs_json END"
    internal = ", ".join(f"'$.{name}'" for name in _INTERNAL_ATTRIBUTES)
    return AttributeColumns(
        f"json_remove({text}, {internal})",
        f"CASE WHEN json_type({text}, '$.prominence') IN ('integer', 'real')"
        f" THEN CAST(json_extract({text}, '$.prominence') AS REAL) END",
        f"CASE WHEN json_type({text}, '$.country_code') = 'text'"
        f" THEN json_extract({text}, '$.country_code') END",
    )


def _chunked(lst: list[str], size: int) -> Generator[list[str], None, None]:
    """Yield successive chunks of the given size."""
    for i in range(0, len(lst), size):
        yield lst[i : i + size]


# Entity type, canonical name, prominence and end of validity.
type _SuggestDetail = tuple[str, str, float, str | None]


def _call_weakly[**P, T](method: Callable[P, T]) -> Callable[P, T]:
    """Wrap a bound method without keeping its object alive.

    A cache that an object keeps of its own method would otherwise form a cycle, and
    the connections would stay open until the garbage collector runs.
    """
    reference = weakref.WeakMethod(method)

    def call(*args: P.args, **kwargs: P.kwargs) -> T:
        bound = reference()
        if bound is None:
            raise ReferenceError("the object of this method no longer exists")
        return bound(*args, **kwargs)

    return call


def _empty_suggest_slot(_entity_id: str) -> list[_SuggestDetail | None]:
    return []


def _empty_entity_slot(_entity_id: str) -> list[EntityRecord | None]:
    return []


def _empty_word_slot(_word: str) -> list[bool]:
    return []


def _read_at_once(
    conn: sqlite3.Connection, columns: str, source: str, parameters: Sequence[object]
) -> list[list[Any]]:
    """Return the rows of ``SELECT {columns} FROM {source}``, read as one value.

    ``sqlite3`` releases the interpreter lock for each row that it reads. With
    several threads, waiting for the lock again can take longer than the search.
    """
    (rows,) = conn.execute(
        f"SELECT json_group_array(json_array({columns})) FROM {source}", parameters
    ).fetchone()
    return json.loads(rows)


def _read_name_rows(
    conn: sqlite3.Connection, entity_ids: list[str], expression: str | None = None
) -> Iterator[list[Any]]:
    """Yield the names of *entity_ids*, or only those matching *expression*."""
    source, match, parameters = "names n", "", ()
    if expression is not None:
        source, match = _MATCHING_NAMES, "f.value_norm MATCH ? AND"
        parameters = (expression,)
    for chunk in _chunked(entity_ids, _BULK_CHUNK_SIZE):
        yield from _read_at_once(
            conn,
            _NAME_COLUMNS,
            f"{source} WHERE {match} n.entity_id IN ({','.join('?' * len(chunk))})",
            (*parameters, *chunk),
        )


def _count_matches(conn: sqlite3.Connection, expression: str) -> int:
    """Count names matching *expression*, up to ``_SUGGEST_MATCH_JOIN_MAX``."""
    return conn.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM names_fts"
        " WHERE value_norm MATCH ? LIMIT ?)",
        (expression, _SUGGEST_MATCH_JOIN_MAX),
    ).fetchone()[0]


def _typed_globs(query_norm: str) -> tuple[str, str] | None:
    """Return GLOB patterns for names that hold the query as typed.

    The first matches names that start with the query and the second names with
    it at a later word. ``None`` means the query has no punctuation to compare.
    """
    if re.search(r"[^\w\s]|_", query_norm) is None:
        return None
    escaped = re.sub(r"[*?\[]", r"[\g<0>]", query_norm)
    boundary = "[^0-9a-z]" if query_norm[0].isalnum() else ""
    return f"{escaped}*", f"*{boundary}{escaped}*"


def _matches_a_name(conn: sqlite3.Connection, expression: str) -> bool | None:
    """Return whether a name matches, or None when the search fails."""
    try:
        row = conn.execute(
            "SELECT 1 FROM names_fts WHERE value_norm MATCH ? LIMIT 1",
            (expression,),
        ).fetchone()
    except sqlite3.DatabaseError:
        return None  # The ranked search reports the failure.
    return row is not None


class _ArabicWords:
    """The Arabic words of the names, found by their folded form.

    The index ignores the accents of Latin letters, and keeps apart the Arabic
    letters that ``fold_for_match()`` folds.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._spellings: dict[str, list[str]] = defaultdict(list)
        for (word,) in conn.execute(
            "SELECT term FROM temp.name_words WHERE term GLOB ?", (_ARABIC_WORD,)
        ):
            self._spellings[fold_for_match(word)].append(word)
        self._folded = sorted(self._spellings)

    def spellings(self, word: str) -> list[str]:
        """Return the words that fold to the same letters as *word*."""
        return self._spellings.get(fold_for_match(word), [])

    def beginnings(self, start: str) -> list[str]:
        """Return the spellings of *start* that a word begins with."""
        folded = fold_for_match(start)
        first = bisect_left(self._folded, folded)
        longer = itertools.takewhile(
            lambda word: word.startswith(folded),
            itertools.islice(self._folded, first, None),
        )
        # Each folded letter stands for one letter of the word.
        return sorted(
            {word[: len(folded)] for key in longer for word in self._spellings[key]}
        )


class _NamePhrase:
    """The search for the names that hold a query, as the index may spell it.

    Each Arabic word is looked up in its own spellings, because the spellings of a
    whole phrase are their product. An FTS5 phrase cannot hold alternatives, so
    :attr:`condition` checks that the words of a name follow one another.

    Attributes:
        expression: FTS5 expression. The last word can be the start of a longer one.
        condition: SQL that a match must also meet, with ``{name}`` for the column of
            the normalized name. Empty if every match of *expression* holds the query.
        parameters: Values for *condition*.
    """

    def __init__(self, query_norm: str, words: _ArabicWords | None) -> None:
        self.query_norm = query_norm
        self._parts = (
            [[query_norm]] if words is None else _spelled_parts(query_norm, words)
        )
        self.expression = self._matching(prefix=True)
        self.condition = ""
        self.parameters: tuple[str, ...] = ()
        if len(self._parts) > 1:
            self.condition = "AND instr(' ' || match_text({name}), ?)"
            self.parameters = (f" {match_text(query_norm)}",)

    def _matching(self, *, prefix: bool, start: str = "") -> str:
        *complete, last = self._parts
        groups = [[escape_fts5_query(text) for text in part] for part in complete]
        groups.append([escape_fts5_query(text, prefix=prefix) for text in last])
        groups[0] = [f"{start}{phrase}" for phrase in groups[0]]
        return " AND ".join(f"({' OR '.join(phrases)})" for phrases in groups)

    def rank(self, name: str) -> tuple[str, tuple[str, ...]]:
        """Return SQL that ranks a match in ``names_fts f`` by where the query falls.

        *name* is the column holding the normalized name.

        A leading match must reach the pool even when interior ones have better
        BM25, and so must a complete word among partial ones.
        """
        query_norm = self.query_norm
        whole, words = f"WHEN {name} = ? THEN 0", ""
        whole_values: tuple[str, ...] = (query_norm,)
        word_values: tuple[str, ...] = ()
        if (typed := _typed_globs(query_norm)) is not None:
            # The index drops punctuation, so names holding the typed punctuation
            # need their own place ahead of each kind.
            leading, interior = typed
            whole = f"WHEN {name} GLOB ? THEN {name} <> ?"
            whole_values = (leading, query_norm)
            # instr() is a cheap first test for a pattern that starts with *.
            words = f"WHEN instr({name}, ?) AND {name} GLOB ? THEN 3"
            word_values = (query_norm, interior)
        if self.condition:
            text = match_text(query_norm)
            at_start = f"instr(match_text({name}), ?) = 1"
            complete = f"instr(' ' || match_text({name}) || ' ', ?)"
            start_value, complete_value = text, f" {text} "
        else:
            at_start = complete = """f.rowid IN (
                     SELECT rowid FROM names_fts WHERE value_norm MATCH ?
                 )"""
            start_value = self._matching(prefix=True, start="^")
            complete_value = self._matching(prefix=False)
        sql = f"""CASE {whole}
                 WHEN {at_start} THEN 2
                 {words}
                 WHEN {complete} THEN 4 ELSE 5 END"""
        return sql, (*whole_values, start_value, *word_values, complete_value)


def _spelled_parts(query_norm: str, words: _ArabicWords) -> list[list[str]]:
    """Return the parts of *query_norm*, each in the spellings that the index has.

    Words with one spelling stay together in one part.
    """
    *complete, last = _WORD.findall(query_norm)
    found = [(word, words.spellings(word)) for word in complete]
    found.append((last, words.beginnings(last)))
    parts: list[list[str]] = []
    for word, spellings in found:
        part = spellings or [word]
        if parts and len(parts[-1]) == len(part) == 1:
            parts[-1] = [f"{parts[-1][0]} {part[0]}"]
        else:
            parts.append(part)
    return parts


def _matching_rows(
    conn: sqlite3.Connection, phrase: _NamePhrase, condition: str
) -> list[int]:
    """Return the rows of the names that hold *phrase*, or the first of too many."""
    source = _MATCHING_NAMES if condition else "names_fts f"
    rows = _read_at_once(
        conn,
        "name",
        f"(SELECT f.rowid AS name FROM {source} WHERE f.value_norm MATCH ?"
        f" {condition} LIMIT ?)",
        (phrase.expression, *phrase.parameters, _SUGGEST_MATCH_JOIN_MAX),
    )
    return [name for (name,) in rows]


def _suggest_type_clause(
    prefixes: frozenset[str] | None,
) -> tuple[str, tuple[str, ...]]:
    if not prefixes:
        return "", ()
    ordered = sorted(prefixes)
    term = "(e.entity_type = ? OR substr(e.entity_type, 1, length(?) + 1) = ? || '.')"
    clause = " OR ".join([term] * len(ordered))
    return f"AND ({clause})", tuple(prefix for prefix in ordered for _ in range(3))


def _legacy_type_clause(prefixes: frozenset[str] | None) -> tuple[str, tuple[str, ...]]:
    if not prefixes:
        return "", ()
    ordered = sorted(prefixes)
    terms = " OR ".join(["e.entity_type LIKE ?"] * len(ordered))
    return f"AND ({terms})", tuple(f"{prefix}%" for prefix in ordered)


class SQLiteEntityStore(EntityStore):
    """SQLite-backed entity store.

    Provides efficient lookups using:
    - Indexed code lookups
    - Indexed exact name lookups
    - FTS5 full-text search

    Connections are pooled. Writable databases are opened in WAL mode.
    """

    # Sorts the relations of an entity, for a layout without the packs' index.
    _relation_order = ""
    # The columns of a layout that holds each field on its own. None means that
    # the fields are read from the layout of the packs.
    _attribute_columns: AttributeColumns | None = None

    def __init__(
        self,
        db_path: str | Path,
        *,
        shipped: bool = False,
        tuning: SQLiteTuning | None = None,
        snapshot: SQLiteSnapshot | MemoryDatabase | None = None,
    ) -> None:
        """Open the database at *db_path*.

        Args:
            db_path: The database, or the file that a database in memory copies.
            shipped: Whether it holds rows of resolvekit's own modules. Without
                this, every row is user data.
            tuning: Connection settings.
            snapshot: The file generation to read. The store then opens the file
                read-only. For a database in memory, the store reads no file, and
                closes the database after its last reader.
        """
        self._db_path = Path(db_path)
        self.name_source: NameSource | None = None
        in_memory = isinstance(snapshot, MemoryDatabase)
        if not in_memory and not self._db_path.exists():
            raise FileNotFoundError(f"Database not found: {db_path}")

        self._tuning = tuning if tuning is not None else SQLiteTuning()
        self._snapshot = snapshot
        self._snapshot_code_systems: frozenset[str] | None = None
        self._snapshot_relation_types: frozenset[str] | None = None
        self._bulk_reads_in_id_order = False

        self._pool_size = self._tuning.pool_size
        self._open_read_only = snapshot is not None
        if snapshot is None:
            self._migrate_relations_temporal_if_writable()
        else:
            snapshot.assert_unchanged()

        self._pool = SQLitePool(self._pool_size, self._create_connection)
        # Keep the cleanup independent of the store and its bound-method cache.
        weakref.finalize(self, self._pool.close)
        if isinstance(snapshot, MemoryDatabase):
            self.on_drained(snapshot.close)
        try:
            if snapshot is not None:
                with self._connection() as conn:
                    self._set_relation_date_columns(conn)
            self._has_fts = self._check_fts5_available()
            with self._connection() as conn:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(names)")}
                entity_columns = {
                    row[1] for row in conn.execute("PRAGMA table_info(entities)")
                }
            self._columns = self._attribute_columns or attribute_columns(
                entity_columns, shipped=shipped
            )
            # An ISO 15924 code has four letters. Builders accept any label, and
            # a longer one is no reason to refuse the entity.
            self._name_script = (
                "CASE WHEN length(script) <= 4 THEN script END"
                if "script" in columns
                else "NULL"
            )
            if snapshot is not None:
                with self._connection() as conn:
                    self._bulk_reads_in_id_order = self._seeks_entities_by_id(conn)
                snapshot.assert_unchanged()
        except BaseException:
            self._pool.close()
            raise

        # Each entity's slot is empty until a read fills it, which lets one bulk
        # query fill many. lru_cache holds no lock that a fork could leave locked.
        self._entity_slot = functools.lru_cache(maxsize=_READ_CACHE_SIZE)(
            _empty_entity_slot
        )
        # The caches below serve only a snapshot, whose rows are known not to change.
        self._suggest_slot = functools.lru_cache(maxsize=_READ_CACHE_SIZE)(
            _empty_suggest_slot
        )
        self._word_slot = functools.lru_cache(maxsize=_READ_CACHE_SIZE)(
            _empty_word_slot
        )
        # Read at the first query in Arabic letters.
        self._arabic_words: _ArabicWords | None = None
        self._cached_name_owners = functools.lru_cache(maxsize=_READ_CACHE_SIZE)(
            _call_weakly(self._read_name_owners)
        )
        self._cached_code_owners = functools.lru_cache(maxsize=_READ_CACHE_SIZE)(
            _call_weakly(self._read_code_owners)
        )
        self._cached_code_owners_any = functools.lru_cache(maxsize=_READ_CACHE_SIZE)(
            _call_weakly(self._read_code_owners_any)
        )
        self._cached_relations = functools.lru_cache(maxsize=_READ_CACHE_SIZE)(
            _call_weakly(self._read_relations)
        )

        self._shipped = shipped
        self._user_rows: EntityStore | None = None

    def _check_fts5_available(self) -> bool:
        """Check if the names_fts FTS5 table exists in the database."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='names_fts'"
            ).fetchone()
            return row is not None

    def _set_relation_date_columns(self, conn: sqlite3.Connection) -> set[str]:
        existing = {row[1] for row in conn.execute("PRAGMA table_info(relations)")}
        self._relation_start = "valid_from" if "valid_from" in existing else "NULL"
        self._relation_end = "valid_until" if "valid_until" in existing else "NULL"
        return existing

    def _migrate_relations_temporal_if_writable(self) -> None:
        """Add missing date columns for directly opened, writable older databases."""
        self._relation_start = self._relation_end = "NULL"
        try:
            conn = sqlite3.connect(self._db_path)
        except sqlite3.OperationalError:
            return
        try:
            existing = self._set_relation_date_columns(conn)
            for col in ("valid_from", "valid_until"):
                if col in existing:
                    continue
                try:
                    conn.execute(f"ALTER TABLE relations ADD COLUMN {col} TEXT")
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if "duplicate column name" in msg:
                        continue
                    if (
                        "readonly" in msg
                        or "read-only" in msg
                        or "no such table" in msg
                    ):
                        return
                    raise
            if {"valid_from", "valid_until"} - existing:
                conn.commit()
                self._set_relation_date_columns(conn)
        finally:
            conn.close()

    def _create_connection(self) -> sqlite3.Connection:
        """Create a new optimized SQLite connection."""
        try:
            return self._configured_connection()
        except sqlite3.OperationalError as exc:
            if self._open_read_only or not self._is_read_only_error(exc):
                raise
            self._open_read_only = True
            return self._configured_connection()

    def _configured_connection(self) -> sqlite3.Connection:
        conn = self._open_connection(read_only=self._open_read_only)
        try:
            conn.row_factory = sqlite3.Row
            self._configure_connection(conn, read_only=self._open_read_only)
        except BaseException:
            conn.close()
            raise
        return conn

    def _open_connection(self, *, read_only: bool) -> sqlite3.Connection:
        if self._snapshot is not None:
            self._snapshot.assert_unchanged()
            return sqlite3.connect(
                self._snapshot.uri, uri=True, check_same_thread=False
            )
        if read_only:
            uri_path = quote(str(self._db_path.resolve()), safe="/")
            return sqlite3.connect(
                f"file:{uri_path}?mode=ro",
                uri=True,
                check_same_thread=False,
            )
        return sqlite3.connect(
            self._db_path,
            check_same_thread=False,
        )

    def _configure_connection(
        self, conn: sqlite3.Connection, *, read_only: bool
    ) -> None:
        """Apply connection pragmas, falling back to read-only-safe settings."""
        if not read_only:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")

        # cache_size pragma uses negative values for kilobytes.
        cache_kb = self._tuning.cache_size_mb * 1024
        conn.execute(f"PRAGMA cache_size=-{cache_kb}")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.create_function("match_text", 1, match_text, deterministic=True)
        conn.execute(
            "CREATE VIRTUAL TABLE temp.name_words USING fts5vocab(main, names_fts, row)"
        )
        mmap_bytes = self._tuning.mmap_size_mb * 1024 * 1024
        conn.execute(f"PRAGMA mmap_size={mmap_bytes}")
        if read_only:
            conn.execute("PRAGMA query_only=ON")

    def _is_read_only_error(self, exc: sqlite3.OperationalError) -> bool:
        message = str(exc).lower()
        return (
            "readonly" in message
            or "read-only" in message
            or "attempt to write" in message
        )

    def _connection(self) -> AbstractContextManager[sqlite3.Connection]:
        return self._pool.lease()

    def attach_user_rows(self, user_rows: EntityStore) -> None:
        """Set the store that answers for the user rows of a shipped store.

        Args:
            user_rows: A store over the user modules composed in alongside the
                shipped ones. This store takes ownership and closes it.
        """
        self._user_rows = user_rows

    def _user_store(self) -> EntityStore | None:
        """Return the store holding this store's user rows, or None."""
        return self._user_rows if self._shipped else self

    @override
    def lookup_user_code(self, system: str, value_norm: str) -> list[str]:
        user = self._user_store()
        return [] if user is None else user.lookup_code(system, value_norm)

    @override
    def lookup_user_name_exact(
        self, value_norm: str, name_kinds: set[str] | None = None
    ) -> list[str]:
        user = self._user_store()
        return [] if user is None else user.lookup_name_exact(value_norm, name_kinds)

    @override
    def user_relations(self, relation_type: str) -> list[tuple[str, RelationRecord]]:
        user = self._user_store()
        if user is not self:
            return [] if user is None else user.user_relations(relation_type)
        # Without an index on the type, the query below reads every relation.
        if relation_type not in self.relation_types():
            return []
        with self._connection() as conn:
            return [
                (
                    entity_id,
                    RelationRecord(
                        relation_type=relation_type,
                        target_id=target_id,
                        valid_from=start,
                        valid_until=end,
                    ),
                )
                for entity_id, target_id, start, end in conn.execute(
                    "SELECT entity_id, target_id,"
                    f" {self._relation_start}, {self._relation_end}"
                    " FROM relations WHERE relation_type = ? ORDER BY entity_id",
                    (relation_type,),
                )
            ]

    def stop_waiting(self) -> None:
        """Wake callers blocked behind a borrowed connection during shutdown."""
        self._pool.stop_waiting()

    def on_drained(self, release: Callable[[], None]) -> None:
        """Attach cleanup before publishing this store to readers."""
        self._pool.call_on_drained(release)

    @override
    def close(self) -> None:
        """Wake waiting readers and close connections as their leases end."""
        self._pool.close()
        if self._user_rows is not None:
            self._user_rows.close()

    @override
    def all_entity_ids(self) -> set[str]:
        """Return all entity IDs in this store."""
        with self._connection() as conn:
            cursor = conn.cursor()
            # Tuples are read faster than rows with named columns.
            cursor.row_factory = None
            rows = cursor.execute("SELECT entity_id FROM entities")
            return {entity_id for (entity_id,) in rows}

    def entity_types(self) -> frozenset[str]:
        """Return every entity type in this store."""
        with self._connection() as conn:
            return frozenset(
                kind
                for (kind,) in conn.execute("SELECT DISTINCT entity_type FROM entities")
            )

    @override
    def entity_types_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        return self._read_entity_column("entity_type", entity_ids)

    @override
    def canonical_names_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        return self._read_entity_column("canonical_name", entity_ids)

    @override
    def _attributes_by_id(
        self, entity_ids: set[str]
    ) -> Iterable[tuple[str, Mapping[str, AttributeValue]]]:
        unread = []
        texts = self._read_entity_column(self._columns.attributes, entity_ids)
        for entity_id, text in texts.items():
            attributes = plain_attributes(text)
            if attributes is None:
                unread.append(entity_id)
            else:
                yield entity_id, attributes
        for entity_id, entity in self.bulk_get_entities(unread).items():
            yield entity_id, entity.attributes

    @override
    def _validity_periods(self) -> Iterable[tuple[str, date | None, date | None]]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT entity_id, valid_from, valid_until FROM entities"
                " WHERE valid_from IS NOT NULL OR valid_until IS NOT NULL"
            ).fetchall()
        read = date.fromisoformat
        return [
            (eid, start and read(start), end and read(end)) for eid, start, end in rows
        ]

    def _read_entity_column(self, column: str, entity_ids: set[str]) -> dict[str, str]:
        return dict(self._read_rows("entities", column, entity_ids))

    def _read_rows(
        self, table: str, column: str, entity_ids: set[str]
    ) -> list[tuple[str, str]]:
        """Return the ID and *column* of each row of *table* with one of the IDs."""
        values: list[tuple[str, str]] = []
        if not entity_ids:
            return values
        with self._connection() as conn:
            if len(entity_ids) >= _SCAN_FROM_IDS:
                cursor = conn.cursor()
                cursor.row_factory = None
                rows = cursor.execute(f"SELECT entity_id, {column} FROM {table}")
                return [(eid, value) for eid, value in rows if eid in entity_ids]
            # Sorted, so that neighbouring chunks read neighbouring pages.
            for chunk in _chunked(sorted(entity_ids), _NARROW_CHUNK_SIZE):
                placeholders = ",".join("?" * len(chunk))
                values.extend(
                    (eid, value)
                    for eid, value in conn.execute(
                        f"SELECT entity_id, {column} FROM {table}"
                        f" WHERE entity_id IN ({placeholders})",
                        chunk,
                    )
                )
        return values

    @override
    def codes_by_id(self, entity_ids: set[str], system: str) -> dict[str, str]:
        if system == "iso_numeric":
            # A record pads these codes.
            return super().codes_by_id(entity_ids, system)
        codes: dict[str, str] = {}
        if not entity_ids:
            return codes
        with self._connection() as conn:
            for chunk in _chunked(sorted(entity_ids), _NARROW_CHUNK_SIZE):
                placeholders = ",".join("?" * len(chunk))
                # The plus sign keeps SQLite from reading the whole system.
                for entity_id, value in conn.execute(
                    "SELECT entity_id, value FROM codes"
                    f" WHERE entity_id IN ({placeholders}) AND +system = ?",
                    (*chunk, system),
                ):
                    codes.setdefault(entity_id, value)
        return codes

    @override
    def iter_names(
        self,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        with_name_meta: bool = False,
    ) -> Iterator[tuple[str, str]] | Iterator[tuple[str, str, str, str]]:
        """Yield name rows for every name in the store.

        Streams rows from the ``names`` table; does not materialise a list.
        When ``entity_type_prefixes`` is given, only names of entities whose
        type starts with one of the prefixes are yielded, so a country-only
        build does not load the names of cities.

        When ``with_name_meta=True``, selects two extra columns (``name_kind``
        and the original-cased ``value``) and yields 4-tuples instead of
        2-tuples. Without a type filter these are read in pages, and no connection
        is held while the caller has a row, so the caller can query the store then.
        The other forms hold a connection until the iterator ends.
        """
        if with_name_meta:
            yield from self._iter_names_meta(entity_type_prefixes=entity_type_prefixes)
        else:
            yield from self._iter_names_base(entity_type_prefixes=entity_type_prefixes)

    def _iter_names_base(
        self, *, entity_type_prefixes: frozenset[str] | None
    ) -> Iterator[tuple[str, str]]:
        """Yield ``(value_norm, entity_id)`` 2-tuples."""
        with self._connection() as conn:
            cur = conn.cursor()
            cur.row_factory = None  # plain tuples are cheaper to read
            if entity_type_prefixes:
                predicates = " OR ".join(
                    "entity_type LIKE ?" for _ in entity_type_prefixes
                )
                params = tuple(f"{prefix}%" for prefix in entity_type_prefixes)
                # Looks up the names of the wanted entities instead of reading all names.
                cur.execute(
                    f"SELECT value_norm, entity_id FROM names WHERE entity_id IN"
                    f" (SELECT entity_id FROM entities WHERE {predicates})",
                    params,
                )
            else:
                cur.execute("SELECT value_norm, entity_id FROM names")
            with contextlib.closing(cur):
                yield from cur

    def _iter_names_meta(
        self, *, entity_type_prefixes: frozenset[str] | None
    ) -> Iterator[tuple[str, str, str, str]]:
        """Yield ``(value_norm, entity_id, name_kind, value)`` 4-tuples.

        ``value`` is the original-cased name string (e.g. ``"AND"`` for
        Andorra's ISO alias). The automaton builder uses it to identify
        code-shaped patterns.
        """
        if not entity_type_prefixes:
            yield from self._iter_name_pages()
            return
        with self._connection() as conn:
            cur = conn.cursor()
            cur.row_factory = None  # plain tuples are cheaper to read
            predicates = " OR ".join(
                "e.entity_type LIKE ?" for _ in entity_type_prefixes
            )
            params = tuple(f"{prefix}%" for prefix in entity_type_prefixes)
            cur.execute(
                f"SELECT n.value_norm, n.entity_id, n.name_kind, n.value"
                f" FROM names n"
                f" JOIN entities e ON n.entity_id = e.entity_id"
                f" WHERE {predicates}",
                params,
            )
            with contextlib.closing(cur):
                yield from cur

    def _iter_name_pages(self) -> Iterator[tuple[str, str, str, str]]:
        """Yield the rows of ``_iter_names_meta`` without holding a connection."""
        # Below every rowid. The packs that resolvekit builds have no table without them.
        last = -math.inf
        while True:
            with self._connection() as conn:
                cur = conn.cursor()
                cur.row_factory = None  # plain tuples are cheaper to read
                page = cur.execute(
                    "SELECT value_norm, entity_id, name_kind, value, rowid FROM names"
                    " WHERE rowid > ? ORDER BY rowid LIMIT ?",
                    (last, _NAME_PAGE_SIZE),
                ).fetchall()
            for value_norm, entity_id, name_kind, value, _ in page:
                yield value_norm, entity_id, name_kind, value
            if len(page) < _NAME_PAGE_SIZE:
                return
            last = page[-1][-1]

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        self._require_open()
        slot = self._entity_slot(entity_id)
        if not slot:
            slot.append(self._read_entities([entity_id]).get(entity_id))
        record = slot[0]
        return None if record is None else record._lent()

    @property
    @override
    def _rows_are_fixed(self) -> bool:
        return self._snapshot is not None

    def _caches_value(self, value: str) -> bool:
        """Return whether a lookup of *value* may be answered from a cache.

        Raises:
            ResolverClosedError: The store is closed. A cached answer must not hide that.
        """
        if self._snapshot is None or len(value) > _CACHED_VALUE_MAX_LENGTH:
            return False
        self._require_open()
        return True

    def _require_open(self) -> None:
        if self._pool._closed:
            raise ResolverClosedError("SQLiteEntityStore has been closed")

    def lookup_code(self, system: str, value_norm: str) -> list[str]:
        cached = self._caches_value(value_norm)
        read = self._cached_code_owners if cached else self._read_code_owners
        return list(read(system, value_norm))

    def _read_code_owners(self, system: str, value_norm: str) -> tuple[str, ...]:
        # Kept apart from lookup_code_any's rows: older databases have no index
        # on value_norm alone.
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT entity_id FROM codes WHERE system = ? AND value_norm = ?"
                " ORDER BY entity_id",
                (system, value_norm),
            ).fetchall()
            return tuple(r["entity_id"] for r in rows)

    def lookup_code_any(self, value_norm: str) -> list[tuple[str, str]]:
        cached = self._caches_value(value_norm)
        read = self._cached_code_owners_any if cached else self._read_code_owners_any
        return list(read(value_norm))

    def _read_code_owners_any(self, value_norm: str) -> tuple[tuple[str, str], ...]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT entity_id, system FROM codes WHERE value_norm = ?"
                " ORDER BY entity_id, system",
                (value_norm,),
            ).fetchall()
            return tuple((r["entity_id"], r["system"]) for r in rows)

    def _iter_code_entity_ids(self, system: str) -> Generator[str, None, None]:
        """Yield owners for a system while the store's read lease is held."""
        with self._connection() as conn:
            for row in conn.execute(
                "SELECT entity_id FROM codes WHERE system = ?", (system,)
            ):
                yield row[0]

    def code_systems(self) -> frozenset[str]:
        with self._connection() as conn:
            if self._snapshot is None:
                return self._read_code_systems(conn)
            systems = self._snapshot_code_systems
            if systems is None:
                self._snapshot.assert_unchanged()
                systems = self._read_code_systems(conn)
                self._snapshot.assert_unchanged()
                self._snapshot_code_systems = systems
            return systems

    @staticmethod
    def _read_code_systems(conn: sqlite3.Connection) -> frozenset[str]:
        # DISTINCT can walk every entry in an index even when only a few
        # systems exist. On canonical schemas, seek directly to each next
        # system. Schemas without a suitable index use ordinary DISTINCT.
        plan = conn.execute(
            "EXPLAIN QUERY PLAN "
            "SELECT system FROM codes WHERE system > ? ORDER BY system LIMIT 1",
            ("",),
        )
        indexed = any(
            row[3].startswith("SEARCH codes ") and "(system>?)" in row[3]
            for row in plan
        )
        if not indexed:
            return frozenset(
                row[0] for row in conn.execute("SELECT DISTINCT system FROM codes")
            )
        rows = conn.execute(
            """
            WITH RECURSIVE known(system) AS (
                SELECT MIN(system) FROM codes
                UNION ALL
                SELECT (
                    SELECT system FROM codes WHERE system > known.system
                    ORDER BY system LIMIT 1
                )
                FROM known WHERE known.system IS NOT NULL
            )
            SELECT system FROM known WHERE system IS NOT NULL
            """
        )
        return frozenset(row[0] for row in rows)

    @override
    def name_languages(self) -> frozenset[str]:
        with self._connection() as conn:
            return frozenset(
                lang
                for (lang,) in conn.execute("SELECT DISTINCT lang FROM names")
                if lang
            )

    @override
    def attribute_names(self) -> frozenset[str]:
        with self._connection() as conn:
            attributes = self._columns.attributes
            rows = conn.execute(
                "SELECT DISTINCT attribute.key FROM entities, json_each("
                f"CASE WHEN json_valid({attributes}) THEN {attributes} END"
                ") AS attribute"
            )
            names = {row[0] for row in rows}
            # Python reads and writes NaN and Infinity. json_valid rejects them.
            for row in conn.execute(
                f"SELECT {attributes} FROM entities WHERE NOT json_valid({attributes})"
            ):
                with contextlib.suppress(json.JSONDecodeError):
                    names.update(json.loads(row[0]))
            return frozenset(names)

    @override
    def relation_types(self) -> frozenset[str]:
        if self._snapshot_relation_types is not None:
            return self._snapshot_relation_types
        with self._connection() as conn:
            try:
                rows = conn.execute(
                    "SELECT DISTINCT relation_type FROM relations"
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []  # database with no relations table
        types = frozenset(r["relation_type"] for r in rows)
        if self._snapshot is not None:
            self._snapshot_relation_types = types
        return types

    def lookup_name_exact(
        self, value_norm: str, name_kinds: set[str] | None = None
    ) -> list[str]:
        cached = self._caches_value(value_norm)
        read = self._cached_name_owners if cached else self._read_name_owners
        owners = read(value_norm)
        return list(
            dict.fromkeys(
                entity_id
                for entity_id, kind in owners
                if not name_kinds or kind in name_kinds
            )
        )

    def _read_name_owners(self, value_norm: str) -> tuple[tuple[str, str], ...]:
        """Return ``(entity_id, name_kind)`` for each owner, by entity ID."""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT DISTINCT entity_id, name_kind FROM names WHERE value_norm = ?"
                " ORDER BY entity_id",
                (value_norm,),
            ).fetchall()
            return tuple((r["entity_id"], r["name_kind"]) for r in rows)

    def _execute_fts_query(
        self,
        conn: sqlite3.Connection,
        fts_expr: str,
        limit: int,
        eligible_ids: frozenset[str] | None = None,
    ) -> list[tuple[str, float, int]]:
        """Run a single FTS5 MATCH query and return ranked results.

        Args:
            conn: Active database connection.
            fts_expr: Pre-escaped FTS5 MATCH expression.
            limit: Maximum number of results to return.

        Returns:
            List of ``(entity_id, score, rank)`` tuples, or empty list on error.
        """
        clause = ""
        parameters: tuple[str, ...] = (fts_expr,)
        if eligible_ids is not None:
            # Bind a single value even when snap is given thousands of candidates.
            clause = "AND entity_id IN (SELECT value FROM json_each(?))"
            parameters += (json.dumps(sorted(eligible_ids)),)
        try:
            rows = conn.execute(
                f"""
                SELECT entity_id, MIN(rank) AS score
                FROM names_fts
                WHERE value_norm MATCH ? {clause}
                GROUP BY entity_id
                ORDER BY score, entity_id
                LIMIT ?
                """,
                (*parameters, limit),
            ).fetchall()
        except sqlite3.DatabaseError as error:
            record_retrieval_failure(ReasonCode.STORE_ERROR, error=error)
            logger.debug("FTS5 MATCH failed for expression: %s", fts_expr)
            return []
        return [(r["entity_id"], abs(r["score"]), i + 1) for i, r in enumerate(rows)]

    def _fulltext_may_match(
        self, conn: sqlite3.Connection, query_norm: str, *, prefix: bool = False
    ) -> bool:
        """Return False when no name holds every word of *query_norm*.

        Most searches find nothing, and ranking no rows still has a cost. No name
        can hold the phrase unless it holds each word, so one check covers both
        searches. FTS5 finds nothing for a word without a token, such as "&",
        while the phrase skips it. An ASCII letter or digit always makes a token.
        *prefix* lets the last word that makes a token be the start of a longer one.
        """
        words = query_norm.split()
        searchable = [word for word in words if _ASCII_ALNUM.search(word)]
        if self._rows_are_fixed:
            complete = searchable[:-1] if prefix else searchable
            if not all(self._holds_word(conn, word) for word in complete):
                return False
            if len(words) == len(complete) == 1:
                return True
        if len(searchable) < len(words):
            return True
        expression = escape_fts5_query_tokens(query_norm) + ("*" if prefix else "")
        found = _matches_a_name(conn, expression)
        return found is None or found

    def _holds_word(self, conn: sqlite3.Connection, word: str) -> bool:
        """Return whether a name may hold *word*. The rows must be fixed."""
        if len(word) > _CACHED_VALUE_MAX_LENGTH:
            return True
        slot = self._word_slot(word)
        if not slot:
            found = _matches_a_name(conn, escape_fts5_query(word))
            if found is None:
                return True
            slot.append(found)
        return slot[0]

    def search_fulltext(
        self,
        query_norm: str,
        fields: set[str] | None = None,
        limit: int = 10,
        *,
        skip_phrase: bool = False,
        _eligible_ids: frozenset[str] | None = None,
    ) -> list[tuple[str, float, int]]:
        # `fields` is unused because SQLite full-text indexes only the "name" field.
        _ = fields
        if not query_norm or not self._has_fts or _eligible_ids == frozenset():
            return []
        scope = () if _eligible_ids is None else (_eligible_ids,)
        with self._connection() as conn:
            if not self._fulltext_may_match(conn, query_norm):
                return []
            if not skip_phrase:
                # Most queries match on the exact phrase.
                escaped_phrase = escape_fts5_query(query_norm)
                results = self._execute_fts_query(conn, escaped_phrase, limit, *scope)
                if results:
                    return results

            # Token-AND fallback for multi-word queries (e.g. "States United").
            tokens = query_norm.split()
            if len(tokens) >= 2:
                and_query = escape_fts5_query_tokens(query_norm, mode="AND")
                return self._execute_fts_query(conn, and_query, limit, *scope)
            return []

    @override
    def _search_fulltext_in_scope(
        self,
        query_norm: str,
        limit: int,
        retain_eligible: Callable[[list[str]], list[str]],
        *,
        deadline: float | None = None,
    ) -> tuple[list[tuple[str, float, int]], bool]:
        if not query_norm or not self._has_fts or limit <= 0:
            return [], True
        window = max(limit, _MAX_SCOPED_FTS_WINDOW)
        expressions = [escape_fts5_query(query_norm)]
        if len(query_norm.split()) >= 2:
            expressions.append(escape_fts5_query_tokens(query_norm, mode="AND"))
        for expression in expressions:
            if deadline is not None and time.monotonic() >= deadline:
                return [], False
            with self._connection() as conn:
                if expression is expressions[0] and not self._fulltext_may_match(
                    conn, query_norm
                ):
                    return [], True
                hits = self._execute_fts_query(conn, expression, window + 1)
            # Eligibility may read this same store with a one-connection pool.
            page = hits[:window]
            eligible = set(retain_eligible([entity_id for entity_id, _, _ in page]))
            retained = [
                (entity_id, score)
                for entity_id, score, _ in page
                if entity_id in eligible
            ]
            complete = len(hits) <= window or len(retained) >= limit
            if retained or not complete:
                return [
                    (entity_id, score, rank)
                    for rank, (entity_id, score) in enumerate(retained[:limit], 1)
                ], complete
            # Only a fully checked empty phrase result permits token reordering.
        return [], True

    def _search_fulltext_for_ids(
        self,
        query_norm: str,
        eligible_ids: frozenset[str],
        limit: int,
    ) -> list[tuple[str, float, int]]:
        return self.search_fulltext(query_norm, limit=limit, _eligible_ids=eligible_ids)

    @staticmethod
    def _seeks_entities_by_id(conn: sqlite3.Connection) -> bool:
        """Return whether a small bulk read yields entities in ID order.

        An index seek does. A database without an index on ``entity_id`` is
        scanned, and yields them in the order they were written.
        """
        placeholders = ",".join("?" * _BULK_CACHED_MAX)
        plan = conn.execute(
            "EXPLAIN QUERY PLAN"
            f" SELECT * FROM entities WHERE entity_id IN ({placeholders})",
            ("",) * _BULK_CACHED_MAX,
        )
        return all(
            row[3].startswith("SEARCH ") and "(entity_id=?)" in row[3] for row in plan
        )

    def bulk_get_entities(self, entity_ids: list[str]) -> dict[str, EntityRecord]:
        if not entity_ids:
            return {}
        if not self._bulk_reads_in_id_order or len(entity_ids) > _BULK_CACHED_MAX:
            return self._read_entities(entity_ids)

        self._require_open()
        # Callers see the order an uncached read returns.
        slots = {eid: self._entity_slot(eid) for eid in sorted(set(entity_ids))}
        missing = [eid for eid, slot in slots.items() if not slot]
        if missing:
            found = self._read_entities(missing)
            for eid in missing:
                slots[eid].append(found.get(eid))
        return {
            eid: record._lent()
            for eid, slot in slots.items()
            if (record := slot[0]) is not None
        }

    def _read_entities(self, entity_ids: list[str]) -> dict[str, EntityRecord]:
        result: dict[str, EntityRecord] = {}

        with self._connection() as conn:
            cursor = conn.cursor()
            # Tuples are read faster than rows with named columns.
            cursor.row_factory = None
            fields = ", ".join(self._columns)
            for chunk in _chunked(entity_ids, _BULK_CHUNK_SIZE):
                placeholders = ",".join("?" * len(chunk))

                entities = cursor.execute(
                    f"SELECT entity_id, entity_type, canonical_name,"
                    f" canonical_name_norm, valid_from, valid_until, {fields}"
                    f" FROM entities WHERE entity_id IN ({placeholders})",
                    chunk,
                ).fetchall()
                if not entities:
                    continue

                # The columns follow the fields of the records.
                names: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
                for row in cursor.execute(
                    f"SELECT entity_id, value, value_norm, name_kind, lang,"
                    f" {self._name_script}, is_preferred"
                    f" FROM names WHERE entity_id IN ({placeholders})",
                    chunk,
                ):
                    names[row[0]].append(row[1:])

                codes: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
                for row in cursor.execute(
                    f"SELECT entity_id, system, value, value_norm"
                    f" FROM codes WHERE entity_id IN ({placeholders})",
                    chunk,
                ):
                    codes[row[0]].append(row[1:])

                relations: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
                for row in cursor.execute(
                    f"SELECT entity_id, relation_type, target_id,"
                    f" {self._relation_start}, {self._relation_end}"
                    f" FROM relations WHERE entity_id IN ({placeholders})"
                    f" {self._relation_order}",
                    chunk,
                ):
                    relations[row[0]].append(row[1:])

                for *entity, attributes, prominence, country_code in entities:
                    eid = entity[0]
                    result[eid] = EntityRecord._from_rows(
                        entity,
                        names=names.get(eid, ()),
                        codes=codes.get(eid, ()),
                        relations=relations.get(eid, ()),
                        attributes=attributes,
                        prominence=prominence,
                        country_code=country_code,
                    )

        return result

    def get_relations(
        self, entity_id: str, relation_type: str | None = None
    ) -> list[str]:
        cached = self._caches_value(entity_id)
        read = self._cached_relations if cached else self._read_relations
        return list(read(entity_id, relation_type))

    def _read_relations(
        self, entity_id: str, relation_type: str | None
    ) -> tuple[str, ...]:
        with self._connection() as conn:
            if relation_type:
                rows = conn.execute(
                    "SELECT target_id FROM relations WHERE entity_id = ? AND relation_type = ?"
                    " ORDER BY target_id",
                    (entity_id, relation_type),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT target_id FROM relations WHERE entity_id = ?"
                    " ORDER BY target_id",
                    (entity_id,),
                ).fetchall()
            return tuple(r["target_id"] for r in rows)

    def get_relations_as_of(
        self, entity_id: str, relation_type: str, as_of: date
    ) -> list[str]:
        """Return target entity IDs for relations active on the given date.

        Half-open interval on the right: a relation with ``valid_until=X`` is
        active for ``as_of < X`` but not for ``as_of >= X``.

        Args:
            entity_id: Source entity ID.
            relation_type: Relation type to filter by.
            as_of: Reference date for the temporal filter.

        Returns:
            List of target entity IDs whose validity window contains ``as_of``.
        """
        if self._relation_start == self._relation_end == "NULL":
            return self.get_relations(entity_id, relation_type)
        as_of_str = as_of.isoformat()
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT target_id FROM relations
                WHERE entity_id = ?
                  AND relation_type = ?
                  AND ({self._relation_start} IS NULL OR {self._relation_start} <= ?)
                  AND ({self._relation_end} IS NULL OR {self._relation_end} > ?)
                ORDER BY target_id
                """,
                (entity_id, relation_type, as_of_str, as_of_str),
            ).fetchall()
        return [r["target_id"] for r in rows]

    def get_reverse_relations(
        self,
        target_id: str,
        relation_type: str,
        *,
        as_of: date | None = None,
    ) -> list[str]:
        return self.bulk_get_reverse_relations(
            [target_id], relation_type, as_of=as_of
        ).get(target_id, [])

    @override
    def bulk_get_reverse_relations(
        self,
        target_ids: Collection[str],
        relation_type: str,
        *,
        as_of: date | None = None,
    ) -> dict[str, list[str]]:
        active, dates = "", ()
        if as_of is not None:
            active = (
                f" AND ({self._relation_start} IS NULL OR {self._relation_start} <= ?)"
                f" AND ({self._relation_end} IS NULL OR {self._relation_end} > ?)"
            )
            dates = (as_of.isoformat(),) * 2
        sources: dict[str, list[str]] = defaultdict(list)
        if not target_ids:
            return {}
        with self._connection() as conn:
            for chunk in _chunked(sorted(set(target_ids)), _NARROW_CHUNK_SIZE):
                placeholders = ",".join("?" * len(chunk))
                for target_id, entity_id in conn.execute(
                    "SELECT target_id, entity_id FROM relations"
                    f" WHERE target_id IN ({placeholders}) AND relation_type = ?"
                    f"{active}",
                    (*chunk, relation_type, *dates),
                ):
                    sources[target_id].append(entity_id)
        # SQLite would sort each chunk as a whole, which takes longer.
        for found in sources.values():
            found.sort()
        return dict(sources)

    @override
    def relation_targets(
        self, entity_ids: Collection[str], relation_type: str
    ) -> set[str]:
        found: set[str] = set()
        with self._connection() as conn:
            for chunk in _chunked(sorted(entity_ids), _NARROW_CHUNK_SIZE):
                placeholders = ",".join("?" * len(chunk))
                found.update(
                    target_id
                    for (target_id,) in conn.execute(
                        "SELECT target_id FROM relations"
                        f" WHERE entity_id IN ({placeholders}) AND relation_type = ?",
                        (*chunk, relation_type),
                    )
                )
        return found

    @override
    def entity_ids_by_type(self, entity_type: str) -> set[str]:
        with self._connection() as conn:
            return {
                entity_id
                for (entity_id,) in conn.execute(
                    "SELECT entity_id FROM entities WHERE entity_type = ?",
                    (entity_type,),
                )
            }

    def list_entities_by_type(self, entity_type: str) -> list[EntityRecord]:
        """Return all entities of the given type.

        Args:
            entity_type: Entity type string to filter by (e.g., "geo.organization").

        Returns:
            List of ``EntityRecord`` objects with the given type.
        """
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT entity_id FROM entities WHERE entity_type = ?",
                (entity_type,),
            ).fetchall()
        entity_ids = [r["entity_id"] for r in rows]
        if not entity_ids:
            return []
        entities = self.bulk_get_entities(entity_ids)
        return list(entities.values())

    def search_prefix(
        self, query_norm: str, field: str, limit: int = 10
    ) -> list[tuple[str, float, int]]:
        """Find name token prefixes with FTS5 or a names-table fallback."""
        if field != "name" or not query_norm:
            return []
        if self._has_fts:
            with self._connection() as conn:
                if not self._fulltext_may_match(conn, query_norm, prefix=True):
                    return []
        return self._search_name_prefix(query_norm, None, limit)

    @property
    @override
    def _suggest_prefix_covers_infix(self) -> bool:
        return True

    @override
    def _search_suggest_prefix(
        self,
        query_norm: str,
        entity_types: frozenset[str] | None,
        limit: int,
        *,
        deadline: float | None = None,
    ) -> list[tuple[str, float, int]]:
        if not query_norm or entity_types == frozenset():
            return []
        if not self._has_fts:
            return self._search_prefix_like(query_norm, limit, entity_types, infix=True)
        return self._search_suggest_fts(
            query_norm,
            entity_types,
            limit,
            prefix=True,
            prominent_first=True,
            deadline=deadline,
        )

    def _search_name_prefix(
        self, query_norm: str, entity_types: frozenset[str] | None, limit: int
    ) -> list[tuple[str, float, int]]:
        if not query_norm or entity_types == frozenset():
            return []
        if not self._has_fts:
            return self._search_prefix_like(query_norm, limit, entity_types)
        return self._search_suggest_fts(query_norm, entity_types, limit, prefix=True)

    def _search_prefix_like(
        self,
        query_norm: str,
        limit: int,
        entity_types: frozenset[str] | None = None,
        *,
        infix: bool = False,
    ) -> list[tuple[str, float, int]]:
        """Fallback prefix search using diacritic-folded LIKE on names table.

        Folds accents on both sides, so that ``"sao"`` finds ``"são"``.
        ``value_norm`` keeps accents, so the fold runs in Python over all rows.
        This is acceptable because only stores without FTS use this path, and
        shipped packs have FTS5.
        """
        query_folded = fold_for_match(query_norm)
        with self._connection() as conn:
            clause, parameters = _suggest_type_clause(entity_types)
            join = "JOIN entities e ON e.entity_id = n.entity_id" if clause else ""
            rows = conn.execute(
                f"SELECT DISTINCT n.entity_id, n.value_norm FROM names n {join}"
                f" WHERE 1 {clause} ORDER BY n.entity_id",
                parameters,
            ).fetchall()

        results: list[tuple[str, float, int]] = []
        seen: set[str] = set()
        for row in rows:
            if len(results) >= limit:
                break
            eid = row["entity_id"]
            if eid in seen:
                continue
            value = fold_for_match(row["value_norm"])
            if value.startswith(query_folded) or (infix and query_folded in value):
                seen.add(eid)
                results.append((eid, 1.0, len(results) + 1))
        return results

    @override
    def _suggest_entities(
        self,
        entity_ids: list[str],
        query_norm: str | None = None,
        *,
        deadline: float | None = None,
    ) -> dict[str, SuggestEntity]:
        if not entity_ids:
            return {}
        if self._snapshot is None:
            details = self._read_suggest_details(entity_ids)
        else:
            self._require_open()
            slots = {eid: self._suggest_slot(eid) for eid in entity_ids}
            missing = [eid for eid, slot in slots.items() if not slot]
            found = self._read_suggest_details(missing)
            for eid in missing:
                slots[eid].append(found.get(eid))
            details = {eid: slot[0] for eid, slot in slots.items() if slot[0]}
        result = {
            eid: SuggestEntity(entity_type, name, prominence, [], valid_until)
            for eid, (entity_type, name, prominence, valid_until) in details.items()
        }
        if query_norm is not None:
            with self._connection() as conn:
                for row in self._suggest_name_rows(
                    conn, entity_ids, query_norm, deadline
                ):
                    if (entity := result.get(row[1])) is not None:
                        entity.names.append((row[0], row[1], row[2], row[3]))
        return result

    def _read_suggest_details(self, entity_ids: list[str]) -> dict[str, _SuggestDetail]:
        details: dict[str, _SuggestDetail] = {}
        if not entity_ids:
            return details
        with self._connection() as conn:
            for chunk in _chunked(entity_ids, _BULK_CHUNK_SIZE):
                placeholders = ",".join("?" * len(chunk))
                for entity_id, entity_type, name, prominence, until in conn.execute(
                    "SELECT entity_id, entity_type, canonical_name,"
                    f" {self._columns.prominence}, valid_until"
                    f" FROM entities WHERE entity_id IN ({placeholders})",
                    chunk,
                ):
                    details[entity_id] = (
                        entity_type,
                        name,
                        prominence or 0.0,
                        until,
                    )
        return details

    @override
    def _suggest_matches(
        self,
        query_norm: str,
        entity_types: frozenset[str] | None,
        limit: int,
        *,
        deadline: float | None = None,
    ) -> dict[str, SuggestEntity] | None:
        """Read the entities of ``_search_suggest_prefix`` with their matching names.

        One pass over the index supplies both, where the separate calls read the
        same matches twice.

        Returns:
            Entities keyed by ID, in no particular order, or ``None`` when the
            caller must search and read separately because the index is missing
            or damaged, or the query matches too much of it. Damage that this
            read does not touch, such as entries for deleted names, goes
            unnoticed.
        """
        if not self._has_fts or not query_norm or entity_types == frozenset():
            return None
        clause, parameters = _suggest_type_clause(entity_types)
        entities = "JOIN entities e ON e.entity_id = n.entity_id"
        join = entities if clause else ""
        with self._connection() as conn:
            expression = query_norm
            try:
                phrase = self._name_phrase(conn, query_norm, deadline)
                expression = phrase.expression
                condition = phrase.condition.format(name="n.value_norm")
                matches = _matching_rows(conn, phrase, condition)
                if len(matches) >= _SUGGEST_MATCH_JOIN_MAX:
                    return None
                check_deadline(deadline)
                if len(matches) <= limit:
                    # So few names cannot belong to more entities than the limit.
                    rows = _read_at_once(
                        conn,
                        _NAME_COLUMNS,
                        f"names n {join}"
                        f" WHERE n.rowid IN ({','.join('?' * len(matches))}) {clause}",
                        (*matches, *parameters),
                    )
                else:
                    # Reading f.value_norm would fetch each names row again.
                    match_rank, priority = phrase.rank("n.value_norm")
                    rows = _read_at_once(
                        conn,
                        # JSON would round the rank to 15 digits.
                        f"{_NAME_COLUMNS}, {match_rank}, printf('%!.17g', f.rank),"
                        f" {self._columns.prominence}",
                        f"{_MATCHING_NAMES} {entities}"
                        f" WHERE f.value_norm MATCH ? {clause} {condition}",
                        (*priority, expression, *parameters, *phrase.parameters),
                    )
            except sqlite3.DatabaseError:
                logger.debug("FTS5 MATCH failed for expression: %s", expression)
                return None

        grouped: dict[str, list[list[Any]]] = defaultdict(list)
        for row in rows:
            grouped[row[1]].append(row)
        entity_ids = list(grouped)
        if len(entity_ids) > limit:
            # The order of _search_suggest_fts().
            entity_ids = heapq.nsmallest(
                limit,
                entity_ids,
                key=lambda entity_id: (
                    min(row[4] for row in grouped[entity_id]),
                    -(grouped[entity_id][0][6] or 0.0),
                    min(float(row[5]) for row in grouped[entity_id]),
                    entity_id,
                ),
            )
        entities = self._suggest_entities(entity_ids)
        for entity_id, entity in entities.items():
            entity.names.extend(
                (row[0], row[1], row[2], row[3]) for row in grouped[entity_id]
            )
        return entities

    def _name_phrase(
        self, conn: sqlite3.Connection, query_norm: str, deadline: float | None
    ) -> _NamePhrase:
        """Return the search for the names that hold *query_norm*.

        Raises:
            TimeoutError: If *deadline* has passed.
        """
        if not has_arabic_spellings(query_norm):
            return _NamePhrase(query_norm, None)
        check_deadline(deadline)
        words = self._arabic_words
        if words is None:
            words = _ArabicWords(conn)
            if self._rows_are_fixed:
                self._arabic_words = words
            check_deadline(deadline)
        return _NamePhrase(query_norm, words)

    def _suggest_name_rows(
        self,
        conn: sqlite3.Connection,
        entity_ids: list[str],
        query_norm: str,
        deadline: float | None,
    ) -> Iterable[list[Any]]:
        """Return name rows of *entity_ids*, limited to index matches when cheap.

        An entity can have dozens of names in other languages. Reading only the
        matching ones saves most of the work, unless a short query matches a
        large part of the index.
        """
        if self._has_fts:
            expression = query_norm
            try:
                expression = self._name_phrase(conn, query_norm, deadline).expression
                if _count_matches(conn, expression) < _SUGGEST_MATCH_JOIN_MAX:
                    return list(_read_name_rows(conn, entity_ids, expression))
            except sqlite3.DatabaseError as error:
                record_retrieval_failure(ReasonCode.STORE_ERROR, error=error)
                logger.debug("FTS5 MATCH failed for expression: %s", expression)
        return _read_name_rows(conn, entity_ids)

    @override
    def iter_suggest_names(
        self,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        entity_type_exclude_prefixes: frozenset[str] | None = None,
    ) -> Generator[tuple[str, str, str, str], None, None]:
        """Yield ``(value_norm, entity_id, name_kind, value)`` 4-tuples.

        Filtered by ``entity_type_prefixes`` when provided. Rows whose entity type
        matches ``entity_type_exclude_prefixes`` are skipped, so exclude wins over
        include.
        """
        if entity_type_prefixes == frozenset():
            return
        include, include_params = _suggest_type_clause(entity_type_prefixes)
        exclude, exclude_params = _suggest_type_clause(entity_type_exclude_prefixes)
        clause = include + (
            f" AND NOT {exclude.removeprefix('AND ')}" if exclude else ""
        )
        join = "JOIN entities e ON n.entity_id = e.entity_id" if clause else ""
        with self._connection() as conn:
            cur = conn.execute(
                f"SELECT n.value_norm, n.entity_id, n.name_kind, n.value"
                f" FROM names n {join} WHERE n.name_kind <> ? {clause}",
                (WHOLE_NAME, *include_params, *exclude_params),
            )
            with contextlib.closing(cur):
                for row in cur:
                    yield row[0], row[1], row[2], row[3]

    @override
    def _iter_whole_names(self) -> Iterator[tuple[str, str, str, str]]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT value_norm, entity_id, name_kind, value"
                " FROM names WHERE name_kind = ?",
                (WHOLE_NAME,),
            ).fetchall()
        for row in rows:
            yield row[0], row[1], row[2], row[3]

    @override
    def search_token_infix(
        self,
        query_norm: str,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        limit: int = 10,
    ) -> list[tuple[str, float, int]]:
        """Search for entities where ``query_norm`` appears as an FTS5 token.

        FTS stores match whole tokens, not substrings inside a token. Other
        stores scan with ``LIKE %query%``.
        """
        if not query_norm or entity_type_prefixes == frozenset():
            return []

        if self._has_fts:
            return self._search_suggest_fts(
                query_norm,
                entity_type_prefixes,
                limit,
                prefix=False,
            )
        return self._search_token_infix_like(
            query_norm,
            entity_type_prefixes=entity_type_prefixes,
            limit=limit,
        )

    def _search_suggest_fts(
        self,
        query_norm: str,
        entity_types: frozenset[str] | None,
        limit: int,
        *,
        prefix: bool,
        prominent_first: bool = False,
        deadline: float | None = None,
    ) -> list[tuple[str, float, int]]:
        """Return the entities with a name that holds the query, best first.

        With *prominent_first*, where the query falls in the name counts first and
        prominence second. A pool of ``limit`` then holds London for "Lon", which many
        names begin with.
        """
        clause, parameters = (
            _suggest_type_clause(entity_types)
            if prefix
            else _legacy_type_clause(entity_types)
        )
        join = (
            "JOIN entities e ON f.entity_id = e.entity_id"
            if clause or prominent_first
            else ""
        )
        order = "score, f.entity_id"
        if prominent_first:
            order = f"{self._columns.prominence} DESC, {order}"
        priority: tuple[str, ...] = ()
        condition = ""
        expression = escape_fts5_query(query_norm)
        with self._connection() as conn:
            try:
                if prefix:
                    phrase = self._name_phrase(conn, query_norm, deadline)
                    expression = phrase.expression
                    condition = phrase.condition.format(name="f.value_norm")
                    parameters = (*parameters, *phrase.parameters)
                    match_rank, priority = phrase.rank("f.value_norm")
                    order = f"MIN({match_rank}), {order}"
                rows = conn.execute(
                    f"""
                    SELECT f.entity_id, MIN(f.rank) AS score
                    FROM names_fts f {join}
                    WHERE f.value_norm MATCH ? {clause} {condition}
                    GROUP BY f.entity_id
                    ORDER BY {order}
                    LIMIT ?
                    """,
                    (expression, *parameters, *priority, limit),
                ).fetchall()
            except sqlite3.DatabaseError as error:
                record_retrieval_failure(ReasonCode.STORE_ERROR, error=error)
                logger.debug("FTS5 MATCH failed for expression: %s", expression)
                return []
        return [(r["entity_id"], abs(r["score"]), i + 1) for i, r in enumerate(rows)]

    def _search_token_infix_like(
        self,
        query_norm: str,
        *,
        entity_type_prefixes: frozenset[str] | None,
        limit: int,
    ) -> list[tuple[str, float, int]]:
        """Non-FTS fallback: LIKE %query% with escaped bounds + type filter."""
        escaped = (
            query_norm.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        clause, parameters = _legacy_type_clause(entity_type_prefixes)
        join = "JOIN entities e ON n.entity_id = e.entity_id" if clause else ""
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT DISTINCT n.entity_id
                FROM names n {join}
                WHERE n.value_norm LIKE ? ESCAPE '\\' {clause}
                ORDER BY n.entity_id
                LIMIT ?
                """,
                (f"%{escaped}%", *parameters, limit),
            ).fetchall()
        return [(r["entity_id"], 1.0, i + 1) for i, r in enumerate(rows)]
