"""Tests for SQLiteEntityStore."""

import os
import sqlite3
import stat
from contextlib import closing

import pytest


@pytest.fixture
def test_db(tmp_path):
    """Create a test SQLite database with sample data."""
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(db_path)

    # Create schema
    conn.executescript("""
        CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            canonical_name_norm TEXT NOT NULL,
            valid_from TEXT,
            valid_until TEXT,
            attrs_json TEXT
        );

        CREATE TABLE names (
            entity_id TEXT NOT NULL,
            name_kind TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            lang TEXT,
            is_preferred INTEGER DEFAULT 0,
            FOREIGN KEY (entity_id) REFERENCES entities(entity_id)
        );

        CREATE TABLE codes (
            entity_id TEXT NOT NULL,
            system TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            PRIMARY KEY (entity_id, system),
            FOREIGN KEY (entity_id) REFERENCES entities(entity_id)
        );

        CREATE TABLE relations (
            entity_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            FOREIGN KEY (entity_id) REFERENCES entities(entity_id)
        );

        CREATE INDEX idx_codes_lookup ON codes(system, value_norm);
        CREATE INDEX idx_names_lookup ON names(value_norm, name_kind);

        -- FTS table
        CREATE VIRTUAL TABLE names_fts USING fts5(
            entity_id,
            value_norm,
            content='names',
            content_rowid='rowid'
        );
    """)

    # Insert test data
    conn.execute("""
        INSERT INTO entities VALUES
        ('country/USA', 'geo.country', 'United States of America', 'united states of america', NULL, NULL, NULL)
    """)
    conn.execute("""
        INSERT INTO codes VALUES
        ('country/USA', 'iso2', 'US', 'us'),
        ('country/USA', 'iso3', 'USA', 'usa')
    """)
    conn.execute("""
        INSERT INTO names VALUES
        ('country/USA', 'canonical', 'United States of America', 'united states of america', 'en', 1),
        ('country/USA', 'alias', 'USA', 'usa', 'en', 0),
        ('country/USA', 'alias', 'America', 'america', 'en', 0)
    """)
    conn.execute("""
        INSERT INTO names_fts(entity_id, value_norm) VALUES
        ('country/USA', 'united states of america'),
        ('country/USA', 'usa'),
        ('country/USA', 'america')
    """)

    conn.commit()
    conn.close()

    return db_path


class TestSQLiteEntityStore:
    """Tests for SQLiteEntityStore."""

    def test_get_entity(self, test_db):
        from resolvekit.core.store.sqlite import SQLiteEntityStore

        store = SQLiteEntityStore(test_db)
        entity = store.get_entity("country/USA")

        assert entity is not None
        assert entity.entity_id == "country/USA"
        assert entity.entity_type == "geo.country"
        assert entity.canonical_name == "United States of America"

    def test_get_entity_not_found(self, test_db):
        from resolvekit.core.store.sqlite import SQLiteEntityStore

        store = SQLiteEntityStore(test_db)
        entity = store.get_entity("country/NONEXISTENT")

        assert entity is None

    def test_lookup_code(self, test_db):
        from resolvekit.core.store.sqlite import SQLiteEntityStore

        store = SQLiteEntityStore(test_db)

        ids = store.lookup_code("iso2", "us")
        assert ids == ["country/USA"]

        ids = store.lookup_code("iso3", "usa")
        assert ids == ["country/USA"]

        ids = store.lookup_code("iso2", "xx")
        assert ids == []

    def test_lookup_name_exact(self, test_db):
        from resolvekit.core.store.sqlite import SQLiteEntityStore

        store = SQLiteEntityStore(test_db)

        ids = store.lookup_name_exact("united states of america")
        assert "country/USA" in ids

        ids = store.lookup_name_exact("usa")
        assert "country/USA" in ids

        ids = store.lookup_name_exact("usa", name_kinds={"canonical"})
        assert ids == []  # USA is an alias, not canonical

    def test_search_fulltext(self, test_db):
        from resolvekit.core.store.sqlite import SQLiteEntityStore

        store = SQLiteEntityStore(test_db)

        results = store.search_fulltext("united states")
        assert len(results) >= 1
        assert results[0][0] == "country/USA"  # entity_id

    def test_bulk_get_entities(self, test_db):
        from resolvekit.core.store.sqlite import SQLiteEntityStore

        store = SQLiteEntityStore(test_db)

        entities = store.bulk_get_entities(["country/USA", "country/NONEXISTENT"])
        assert "country/USA" in entities
        assert "country/NONEXISTENT" not in entities

    def test_get_entity_loads_attrs_json(self, test_db):
        """Test that attrs_json is parsed and loaded into EntityRecord.attributes."""
        import json

        from resolvekit.core.store.sqlite import SQLiteEntityStore

        # Insert an entity with attrs_json
        conn = sqlite3.connect(test_db)
        attrs = {"country_code": "DE", "population": 83000000, "is_eu_member": True}
        conn.execute(
            """
            INSERT INTO entities (entity_id, entity_type, canonical_name, canonical_name_norm, attrs_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                "country/DEU",
                "geo.country",
                "Germany",
                "germany",
                json.dumps(attrs),
            ),
        )
        conn.commit()
        conn.close()

        store = SQLiteEntityStore(test_db)
        entity = store.get_entity("country/DEU")

        assert entity is not None
        assert entity.attributes["country_code"] == "DE"
        assert entity.attributes["population"] == 83000000
        assert entity.attributes["is_eu_member"] is True

    def test_get_entity_handles_null_attrs_json(self, test_db):
        """Test that NULL attrs_json results in empty attributes dict."""
        from resolvekit.core.store.sqlite import SQLiteEntityStore

        # USA entity already has NULL attrs_json from fixture
        store = SQLiteEntityStore(test_db)
        entity = store.get_entity("country/USA")

        assert entity is not None
        assert entity.attributes == {}

    def test_get_entity_handles_invalid_attrs_json(self, test_db):
        """Test that invalid JSON in attrs_json results in empty attributes dict."""
        from resolvekit.core.store.sqlite import SQLiteEntityStore

        # Insert an entity with invalid JSON
        conn = sqlite3.connect(test_db)
        conn.execute(
            """
            INSERT INTO entities (entity_id, entity_type, canonical_name, canonical_name_norm, attrs_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                "country/INVALID",
                "geo.country",
                "Invalid",
                "invalid",
                "{not valid json",
            ),
        )
        conn.commit()
        conn.close()

        store = SQLiteEntityStore(test_db)
        entity = store.get_entity("country/INVALID")

        assert entity is not None
        assert entity.attributes == {}

    def test_pool_size_zero_raises(self, test_db):
        """Test that pool_size=0 raises ValueError."""
        from resolvekit.core.store.sqlite import SQLiteTuning

        with pytest.raises(ValueError, match="pool_size must be >= 1"):
            SQLiteTuning(pool_size=0)

    def test_pool_size_negative_raises(self, test_db):
        """Test that negative pool_size raises ValueError."""
        from resolvekit.core.store.sqlite import SQLiteTuning

        with pytest.raises(ValueError, match="pool_size must be >= 1"):
            SQLiteTuning(pool_size=-1)

    def test_pool_size_valid(self, test_db):
        """Test that valid pool_size works correctly."""
        from resolvekit.core.store.sqlite import SQLiteEntityStore, SQLiteTuning

        store = SQLiteEntityStore(test_db, tuning=SQLiteTuning(pool_size=1))
        entity = store.get_entity("country/USA")
        assert entity is not None

    def test_read_only_datapack_opens_without_wal(self, tmp_path):
        """Read-only datapacks should remain readable."""
        from resolvekit.core.store.sqlite import SQLiteEntityStore

        db_path = tmp_path / "readonly.db"
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE entities (
                entity_id TEXT PRIMARY KEY,
                entity_type TEXT NOT NULL,
                canonical_name TEXT NOT NULL,
                canonical_name_norm TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT
            );
            CREATE TABLE names (
                entity_id TEXT NOT NULL,
                name_kind TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                lang TEXT,
                is_preferred INTEGER DEFAULT 0
            );
            CREATE TABLE codes (
                entity_id TEXT NOT NULL,
                system TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                PRIMARY KEY (entity_id, system)
            );
            CREATE TABLE relations (
                entity_id TEXT NOT NULL,
                relation_type TEXT NOT NULL,
                target_id TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);
            INSERT INTO entities VALUES
            ('country/USA', 'geo.country', 'United States', 'united states', NULL, NULL);
            """
        )
        conn.commit()
        conn.close()

        original_mode = stat.S_IMODE(os.stat(tmp_path).st_mode)
        os.chmod(tmp_path, stat.S_IREAD | stat.S_IEXEC)
        try:
            store = SQLiteEntityStore(db_path)
            entity = store.get_entity("country/USA")
            store.close()
        finally:
            os.chmod(tmp_path, original_mode)

        assert entity is not None
        assert entity.entity_id == "country/USA"

    def test_operations_after_close_raise(self, test_db):
        """Closed stores should fail fast instead of blocking."""
        from resolvekit.core.store.sqlite import SQLiteEntityStore

        store = SQLiteEntityStore(test_db)
        store.close()

        with pytest.raises(RuntimeError, match="closed"):
            store.get_entity("country/USA")

    def test_search_fulltext_token_and_fallback(self, tmp_path):
        """Word-reordered query should match via AND-token fallback."""
        import sqlite3

        from resolvekit.core.store.sqlite import SQLiteEntityStore

        db_path = tmp_path / "and_fallback.db"
        conn = sqlite3.connect(db_path)
        conn.executescript("""
            CREATE TABLE entities (
                entity_id TEXT PRIMARY KEY,
                entity_type TEXT NOT NULL,
                canonical_name TEXT NOT NULL,
                canonical_name_norm TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT
            );
            CREATE TABLE names (
                entity_id TEXT NOT NULL,
                name_kind TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                lang TEXT,
                is_preferred INTEGER DEFAULT 0
            );
            CREATE TABLE codes (
                entity_id TEXT NOT NULL,
                system TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                PRIMARY KEY (entity_id, system)
            );
            CREATE TABLE relations (
                entity_id TEXT NOT NULL,
                relation_type TEXT NOT NULL,
                target_id TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);
        """)
        conn.execute(
            "INSERT INTO entities VALUES ('country/USA', 'geo.country', 'United States', 'united states', NULL, NULL)"
        )
        conn.execute(
            "INSERT INTO names VALUES ('country/USA', 'canonical', 'United States', 'united states', 'en', 1)"
        )
        conn.execute(
            "INSERT INTO names_fts(entity_id, value_norm) VALUES ('country/USA', 'united states')"
        )
        conn.commit()
        conn.close()

        store = SQLiteEntityStore(db_path)
        # "states united" is a word-reordered form — phrase match fails, AND fallback finds it
        results = store.search_fulltext("states united")
        assert len(results) >= 1
        assert results[0][0] == "country/USA"

    def test_search_fulltext_partial_no_false_positive(self, tmp_path):
        """Partial-match query should NOT resolve — only one token overlaps."""
        import sqlite3

        from resolvekit.core.store.sqlite import SQLiteEntityStore

        db_path = tmp_path / "partial_match.db"
        conn = sqlite3.connect(db_path)
        conn.executescript("""
            CREATE TABLE entities (
                entity_id TEXT PRIMARY KEY,
                entity_type TEXT NOT NULL,
                canonical_name TEXT NOT NULL,
                canonical_name_norm TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT
            );
            CREATE TABLE names (
                entity_id TEXT NOT NULL,
                name_kind TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                lang TEXT,
                is_preferred INTEGER DEFAULT 0
            );
            CREATE TABLE codes (
                entity_id TEXT NOT NULL,
                system TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                PRIMARY KEY (entity_id, system)
            );
            CREATE TABLE relations (
                entity_id TEXT NOT NULL,
                relation_type TEXT NOT NULL,
                target_id TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);
        """)
        conn.execute(
            "INSERT INTO entities VALUES ('country/USA', 'geo.country', 'United States', 'united states', NULL, NULL)"
        )
        conn.execute(
            "INSERT INTO names VALUES ('country/USA', 'canonical', 'United States', 'united states', 'en', 1)"
        )
        conn.execute(
            "INSERT INTO names_fts(entity_id, value_norm) VALUES ('country/USA', 'united states')"
        )
        conn.commit()
        conn.close()

        store = SQLiteEntityStore(db_path)
        # "united foobar": only one token matches — should NOT return results
        # (AND fallback requires ALL tokens present)
        results = store.search_fulltext("united foobar")
        assert results == []

    def test_search_fulltext_single_word_no_extra_fallback(self, tmp_path):
        """Single-word query that misses should return empty — no unnecessary fallback."""
        import sqlite3

        from resolvekit.core.store.sqlite import SQLiteEntityStore

        db_path = tmp_path / "single_word.db"
        conn = sqlite3.connect(db_path)
        conn.executescript("""
            CREATE TABLE entities (
                entity_id TEXT PRIMARY KEY,
                entity_type TEXT NOT NULL,
                canonical_name TEXT NOT NULL,
                canonical_name_norm TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT
            );
            CREATE TABLE names (
                entity_id TEXT NOT NULL,
                name_kind TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                lang TEXT,
                is_preferred INTEGER DEFAULT 0
            );
            CREATE TABLE codes (
                entity_id TEXT NOT NULL,
                system TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                PRIMARY KEY (entity_id, system)
            );
            CREATE TABLE relations (
                entity_id TEXT NOT NULL,
                relation_type TEXT NOT NULL,
                target_id TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);
        """)
        conn.execute(
            "INSERT INTO entities VALUES ('country/USA', 'geo.country', 'United States', 'united states', NULL, NULL)"
        )
        conn.execute(
            "INSERT INTO names VALUES ('country/USA', 'canonical', 'United States', 'united states', 'en', 1)"
        )
        conn.execute(
            "INSERT INTO names_fts(entity_id, value_norm) VALUES ('country/USA', 'united states')"
        )
        conn.commit()
        conn.close()

        store = SQLiteEntityStore(db_path)
        # Single word that doesn't exist at all — no fallback should inflate results
        results = store.search_fulltext("zzznomatch")
        assert results == []

    def test_relation_types_returns_distinct_set(self, tmp_path):
        """relation_types() returns the frozenset of DISTINCT relation_type values present."""
        import sqlite3

        from resolvekit.core.store.sqlite import SQLiteEntityStore

        db_path = tmp_path / "rel_types.db"
        conn = sqlite3.connect(db_path)
        conn.executescript("""
            CREATE TABLE entities (
                entity_id TEXT PRIMARY KEY,
                entity_type TEXT NOT NULL,
                canonical_name TEXT NOT NULL,
                canonical_name_norm TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT
            );
            CREATE TABLE names (
                entity_id TEXT NOT NULL,
                name_kind TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                lang TEXT,
                is_preferred INTEGER DEFAULT 0
            );
            CREATE TABLE codes (
                entity_id TEXT NOT NULL,
                system TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                PRIMARY KEY (entity_id, system)
            );
            CREATE TABLE relations (
                entity_id TEXT NOT NULL,
                relation_type TEXT NOT NULL,
                target_id TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);
            INSERT INTO entities VALUES
                ('country/A', 'geo.country', 'A', 'a', NULL, NULL),
                ('country/B', 'geo.country', 'B', 'b', NULL, NULL),
                ('region/R', 'geo.region', 'R', 'r', NULL, NULL);
        """)
        conn.executemany(
            "INSERT INTO relations (entity_id, relation_type, target_id) VALUES (?, ?, ?)",
            [
                ("country/A", "contained_in", "region/R"),
                ("country/B", "contained_in", "region/R"),
                ("country/A", "member_of", "region/R"),
            ],
        )
        conn.commit()
        conn.close()

        store = SQLiteEntityStore(db_path)
        result = store.relation_types()
        assert isinstance(result, frozenset)
        assert result == frozenset({"contained_in", "member_of"})

    def test_relation_types_returns_empty_frozenset_when_table_absent(self, tmp_path):
        """relation_types() returns frozenset() for a DB with no relations table."""
        import sqlite3

        from resolvekit.core.store.sqlite import SQLiteEntityStore

        db_path = tmp_path / "no_relations.db"
        conn = sqlite3.connect(db_path)
        # Minimal schema without a relations table; migration will fail gracefully
        # because the DB is written before SQLiteEntityStore opens it.
        conn.executescript("""
            CREATE TABLE entities (
                entity_id TEXT PRIMARY KEY,
                entity_type TEXT NOT NULL,
                canonical_name TEXT NOT NULL,
                canonical_name_norm TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT
            );
            CREATE TABLE names (
                entity_id TEXT NOT NULL,
                name_kind TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                lang TEXT,
                is_preferred INTEGER DEFAULT 0
            );
            CREATE TABLE codes (
                entity_id TEXT NOT NULL,
                system TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                PRIMARY KEY (entity_id, system)
            );
            CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);
            INSERT INTO entities VALUES
                ('country/USA', 'geo.country', 'United States', 'united states', NULL, NULL);
        """)
        conn.commit()
        conn.close()

        store = SQLiteEntityStore(db_path)
        result = store.relation_types()
        assert result == frozenset()


def test_configuration_failure_closes_current_and_previous_connections(
    test_db, monkeypatch
):
    from resolvekit.core.store.sqlite import SQLiteEntityStore

    opened = []

    def configure(self, conn, *, read_only):
        opened.append(conn)
        if len(opened) == 2:
            raise ValueError("configuration failed")

    monkeypatch.setattr(SQLiteEntityStore, "_configure_connection", configure)
    with pytest.raises(ValueError, match="configuration failed") as retained:
        SQLiteEntityStore(test_db)
    assert retained.traceback and len(opened) == 2
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")


@pytest.mark.parametrize("kind", ["names", "metadata", "suggest"])
def test_temp_cleanup_after_stream_close(test_db, monkeypatch, kind):
    import shutil
    from collections.abc import Generator
    from pathlib import Path

    from resolvekit.core.store.composed_sqlite import TemporarySQLiteEntityStore

    directory = test_db.parent / "temporary"
    directory.mkdir()
    database = test_db.rename(directory / "entities.sqlite")
    store = TemporarySQLiteEntityStore(database, temp_dir=directory)
    removed = []
    rmtree = shutil.rmtree

    def observe_cleanup(path, **kw):
        if Path(path) == directory:
            removed.append(path)
            if Path("/proc/self/fd").is_dir():
                assert not any(
                    fd.resolve() == database for fd in Path("/proc/self/fd").iterdir()
                )
        rmtree(path, **kw)

    monkeypatch.setattr(shutil, "rmtree", observe_cleanup)
    rows = (
        store.iter_suggest_names()
        if kind == "suggest"
        else store.iter_names(with_name_meta=kind == "metadata")
    )
    next(rows)
    store.close()
    store.close()
    assert database.exists()
    with pytest.raises(RuntimeError, match="closed"):
        store.all_entity_ids()
    assert isinstance(rows, Generator)
    rows.close()
    assert not directory.exists()
    assert len(removed) == 1


@pytest.mark.parametrize("return_first", [False, True])
def test_pool_closes_idle_and_late_returns_once(test_db, return_first):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from resolvekit.core.store.sqlite import SQLiteEntityStore, SQLiteTuning

    store = SQLiteEntityStore(test_db, tuning=SQLiteTuning(pool_size=1))
    acquired, resume = Event(), Event()

    def borrow():
        with store._connection() as conn:
            acquired.set()
            assert resume.wait(5)
            assert conn.execute("SELECT 1").fetchone()[0] == 1
            return conn

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(borrow)
        try:
            assert acquired.wait(5)
            if not return_first:
                store.close()
        finally:
            resume.set()
        returned = future.result(timeout=5)
        store.close()
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            returned.execute("SELECT 1")
    assert test_db.exists()


def test_closing_wakes_blocked_reader_without_waiting_for_lease(test_db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from resolvekit.core.store.sqlite import SQLiteEntityStore, SQLiteTuning

    store = SQLiteEntityStore(test_db, tuning=SQLiteTuning(pool_size=1))
    blocked = Event()
    wait = store._pool._available.wait

    def observed_wait(timeout=None):
        blocked.set()
        return wait(timeout)

    with ThreadPoolExecutor(1) as workers, store._connection() as held:
        monkeypatch.setattr(store._pool._available, "wait", observed_wait)
        future = workers.submit(store.all_entity_ids)
        assert blocked.wait(3)
        store.close()
        with pytest.raises(RuntimeError, match="closed"):
            future.result(timeout=2)
        assert held.execute("SELECT 1").fetchone()[0] == 1


def test_pool_hands_out_the_connection_returned_last(test_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from resolvekit.core.store.sqlite import SQLiteEntityStore, SQLiteTuning

    threads = 3
    store = SQLiteEntityStore(test_db, tuning=SQLiteTuning(pool_size=threads))
    pool = store._pool
    # Each thread holds one connection until all of them do.
    holding = Barrier(threads, timeout=10)

    def read_together(_):
        with store._connection() as conn:
            holding.wait()
            return conn, conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]

    def read_often(_):
        for _ in range(200):
            assert store.all_entity_ids() == {"country/USA"}

    with closing(store), ThreadPoolExecutor(threads) as workers:
        connections, counts = zip(
            *workers.map(read_together, range(threads)), strict=True
        )
        assert set(connections) == pool._live
        assert counts == (1,) * threads

        first, second = pool.acquire(), pool.acquire()
        pool.release(second)
        pool.release(first)
        for _ in range(threads):
            with store._connection() as conn:
                assert conn is first

        list(workers.map(read_often, range(threads * 2)))
        assert set(pool._idle) == pool._live == set(connections)


def test_abandoned_temporary_store_removes_database(test_db):
    import gc
    import weakref

    from resolvekit.core.store.composed_sqlite import TemporarySQLiteEntityStore

    directory = test_db.parent / "temporary"
    directory.mkdir()
    database = test_db.rename(directory / "entities.sqlite")
    store = TemporarySQLiteEntityStore(database, temp_dir=directory)
    ref = weakref.ref(store)
    assert store.all_entity_ids()
    del store
    gc.collect()
    assert ref() is None
    assert not directory.exists()


def test_child_does_not_touch_parent_pool_or_cleanup(test_db):
    from resolvekit.core.store import _sqlite_pool
    from resolvekit.core.store.composed_sqlite import TemporarySQLiteEntityStore

    directory = test_db.parent / "temporary"
    directory.mkdir()
    database = test_db.rename(directory / "entities.sqlite")
    store = TemporarySQLiteEntityStore(database, temp_dir=directory)
    pool = store._pool
    parent_state = dict(vars(pool))
    parent_connections = set(pool._live)
    borrowed = pool.acquire()
    # Simulate the child's view: a lease and the lock were held at fork.
    held = pool._available
    held.acquire()
    try:
        pool._reset_after_fork()
        assert store.all_entity_ids() == {"country/USA"}
        pool.release(borrowed)
        assert borrowed not in pool._idle
        store.close()
        assert database.exists()
    finally:
        held.release()
        child_connections = pool._live
        vars(pool).clear()
        vars(pool).update(parent_state)
        _sqlite_pool._inherited[:] = [
            conn for conn in _sqlite_pool._inherited if conn not in parent_connections
        ]
        for conn in child_connections:
            conn.close()

    # Back in the parent, the lease returns and closing removes the directory.
    assert borrowed.execute("SELECT 1").fetchone()[0] == 1
    pool.release(borrowed)
    store.close()
    assert not directory.exists()


def test_code_systems_listing_handles_repeated_keys_and_empty_table(test_db):
    from resolvekit.core.store.sqlite import SQLiteEntityStore

    with sqlite3.connect(test_db) as conn:
        conn.execute("INSERT INTO codes VALUES ('other','iso2','AA','aa')")
    store = SQLiteEntityStore(test_db)
    try:
        assert store.code_systems() == {"iso2", "iso3"}
    finally:
        store.close()

    with sqlite3.connect(test_db) as conn:
        conn.execute("DELETE FROM codes")
    empty_store = SQLiteEntityStore(test_db)
    try:
        assert empty_store.code_systems() == frozenset()
    finally:
        empty_store.close()


def test_snapshot_code_inventory_seeks_and_caches(test_db):
    from resolvekit.core.sqlite_snapshot import SQLiteSnapshot
    from resolvekit.core.store.sqlite import SQLiteEntityStore, SQLiteTuning

    with closing(sqlite3.connect(test_db)) as conn:
        conn.executemany(
            "INSERT INTO codes VALUES (?, ?, ?, ?)",
            ((f"entity/{i}", "reg", str(i), str(i)) for i in range(10_000)),
        )
        conn.commit()
    store = SQLiteEntityStore(
        test_db,
        snapshot=SQLiteSnapshot.capture(test_db),
        tuning=SQLiteTuning(pool_size=1),
    )
    try:
        # Interrupt any inventory query that steps through the whole index.
        with store._connection() as conn:
            conn.set_progress_handler(lambda: 1, 2000)
        expected = frozenset({"iso2", "iso3", "reg"})
        assert store.code_systems() == expected
        with store._connection() as conn:
            conn.set_progress_handler(lambda: 1, 1)
        assert store.code_systems() == expected
    finally:
        store.close()
    with pytest.raises(RuntimeError, match="closed"):
        store.code_systems()


def test_snapshot_code_inventory_without_leading_index(test_db):
    from resolvekit.core.sqlite_snapshot import SQLiteSnapshot
    from resolvekit.core.store.sqlite import SQLiteEntityStore

    with closing(sqlite3.connect(test_db)) as conn:
        conn.execute("DROP INDEX idx_codes_lookup")
        conn.commit()
    store = SQLiteEntityStore(test_db, snapshot=SQLiteSnapshot.capture(test_db))
    try:
        assert store.code_systems() == frozenset({"iso2", "iso3"})
    finally:
        store.close()


def test_writable_code_inventory_reflects_new_rows(test_db):
    from resolvekit.core.store.sqlite import SQLiteEntityStore

    store = SQLiteEntityStore(test_db)
    try:
        assert store.code_systems() == frozenset({"iso2", "iso3"})
        with store._connection() as conn:
            conn.execute(
                "INSERT INTO codes VALUES ('country/USA', 'reg', '007', '007')"
            )
            conn.commit()
        assert store.code_systems() == frozenset({"iso2", "iso3", "reg"})
    finally:
        store.close()


def test_bounded_name_count_stops_without_reading_all_names(test_db):
    from resolvekit.core.store.sqlite import SQLiteEntityStore, SQLiteTuning

    with closing(sqlite3.connect(test_db)) as conn:
        conn.executemany(
            "INSERT INTO names VALUES ('country/USA', 'alias', ?, ?, 'en', 0)",
            ((str(i), str(i)) for i in range(8_000)),
        )
        conn.commit()
    store = SQLiteEntityStore(test_db, tuning=SQLiteTuning(pool_size=1))
    try:
        with store._connection() as conn:
            conn.set_progress_handler(lambda: 1, 2000)
        assert store.bounded_suggest_name_count(5) == 5
    finally:
        store.close()


def test_lease_attached_after_the_pool_drained_is_released_at_once(test_db):
    from resolvekit.core.store import SQLiteEntityStore

    released = []
    store = SQLiteEntityStore(test_db)
    store.on_drained(lambda: released.append("open"))
    assert not released
    store.close()
    store.on_drained(lambda: released.append("closed"))
    assert released == ["open", "closed"]
