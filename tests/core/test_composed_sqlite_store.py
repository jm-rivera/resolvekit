"""Tests for composed SQLite stores (cache miss + hit paths)."""

from __future__ import annotations

import errno
import json
import os
import pickle
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit._core.datapack import (
    NORMALIZER_VERSION,
    DataPackLoader,
    LoadedDataPack,
)
from resolvekit._core.errors import ModuleConflictError
from resolvekit._core.store import memory_database
from resolvekit._core.store.composed_sqlite import (
    PersistentSQLiteEntityStore,
    TemporarySQLiteEntityStore,
    _compose_cache_key,
    compose_base_module_store,
)


def _make_datapack(
    base_path: Path,
    *,
    module_id: str,
    entity_rows: list[tuple[str, str, str]],
    relation_rows: list[tuple[str, str, str]] | None = None,
    code_rows: list[tuple[str, str, str]] | None = None,
    domain: str = "geo",
    datapack_id: str | None = None,
    shipped: bool = False,
) -> Path:
    base_path.mkdir(parents=True, exist_ok=True)
    db_path = base_path / "entities.sqlite"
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
        """
    )

    for entity_id, entity_type, canonical_name in entity_rows:
        normalized = canonical_name.casefold()
        conn.execute(
            "INSERT INTO entities VALUES (?, ?, ?, ?, NULL, NULL)",
            (entity_id, entity_type, canonical_name, normalized),
        )
        conn.execute(
            "INSERT INTO names VALUES (?, 'canonical', ?, ?, 'en', 1)",
            (entity_id, canonical_name, normalized),
        )
        conn.execute(
            "INSERT INTO names_fts(entity_id, value_norm) VALUES (?, ?)",
            (entity_id, normalized),
        )

    for entity_id, relation_type, target_id in relation_rows or []:
        conn.execute(
            "INSERT INTO relations VALUES (?, ?, ?)",
            (entity_id, relation_type, target_id),
        )

    for entity_id, system, value in code_rows or []:
        conn.execute(
            "INSERT INTO codes VALUES (?, ?, ?, ?)",
            (entity_id, system, value, value.casefold()),
        )

    conn.commit()
    conn.close()

    pack_id = datapack_id or f"{module_id}-v1"
    metadata = {
        "datapack_id": pack_id,
        "module_id": module_id,
        "domain_pack_id": domain,
        "module_dependencies": [],
        "entity_schema_version": "1.0",
        "feature_schema_version": f"{domain}.features.v1",
        "normalizer_version": NORMALIZER_VERSION,
        "index_versions": {"fts": "fts5"},
        "build_timestamp": "2024-01-01T00:00:00Z",
        "source_datasets": ["test"],
        "shipped": shipped,
    }
    (base_path / "metadata.json").write_text(json.dumps(metadata))
    return base_path


def test_compose_base_module_store_merges_entities_relations_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cache miss merges entities and relations into a persistent store."""
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))

    loader = DataPackLoader()
    regions = loader.load(
        _make_datapack(
            tmp_path / "geo_regions",
            module_id="geo.regions",
            entity_rows=[("region/NAM", "geo.region", "North America")],
        )
    )
    countries = loader.load(
        _make_datapack(
            tmp_path / "geo_countries",
            module_id="geo.countries",
            entity_rows=[("country/USA", "geo.country", "United States")],
            relation_rows=[("country/USA", "contained_in", "region/NAM")],
        )
    )

    # Cache miss: result is a PersistentSQLiteEntityStore
    # backed by the cache file (not TemporarySQLiteEntityStore).
    store = compose_base_module_store(domain="geo", loaded_packs=[regions, countries])
    db_path = store._db_path

    with closing(sqlite3.connect(db_path)) as conn:
        indexes = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
            " AND sql IS NOT NULL ORDER BY rowid"
        ).fetchall()
        rowid_tables = conn.execute(
            "SELECT name FROM pragma_table_list WHERE type = 'table' AND NOT wr"
            " AND name IN ('entities', 'names', 'codes', 'relations') ORDER BY name"
        ).fetchall()
    # SQLite may choose between two indexes by their order.
    assert indexes == [
        ("idx_entities_type",),
        ("idx_names_lookup",),
        ("idx_relations_target",),
        ("idx_codes_value",),
    ]
    assert rowid_tables == [("entities",), ("names",), ("relations",)]

    assert store.lookup_name_exact("north america") == ["region/NAM"]
    assert store.lookup_name_exact("united states") == ["country/USA"]
    assert store.get_relations("country/USA", "contained_in") == ["region/NAM"]
    assert db_path.exists()

    store.close()
    assert db_path.exists(), "Cache file must persist after close()"


def test_compose_base_module_store_rejects_overlapping_entities(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))

    loader = DataPackLoader()
    left = loader.load(
        _make_datapack(
            tmp_path / "geo_one",
            module_id="geo.one",
            entity_rows=[("country/USA", "geo.country", "United States")],
        )
    )
    right = loader.load(
        _make_datapack(
            tmp_path / "geo_two",
            module_id="geo.two",
            entity_rows=[("country/USA", "geo.country", "United States of America")],
        )
    )

    first = loader.load(
        _make_datapack(
            tmp_path / "geo_first",
            module_id="geo.first",
            entity_rows=[("country/FRA", "geo.country", "France")],
        )
    )

    with pytest.raises(ModuleConflictError) as error:
        compose_base_module_store(domain="geo", loaded_packs=[right, left, first])
    assert error.value.left_module_id == "geo.one"
    assert error.value.right_module_id == "geo.two"
    assert error.value.overlapping_entity_ids == ["country/USA"]


def test_resolvekits_own_modules_can_hold_the_same_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    loader = DataPackLoader()
    area, city = (
        loader.load(
            _make_datapack(
                tmp_path / module_id,
                module_id=module_id,
                entity_rows=[("nuts/DE212", entity_type, "Munich")],
                code_rows=[("nuts/DE212", "nuts", "DE212")],
                shipped=True,
            )
        )
        for module_id, entity_type in (
            ("geo.admin3", "geo.admin3"),
            ("geo.cities", "geo.city"),
        )
    )
    # This module ID comes before theirs in the alphabet.
    own = loader.load(
        _make_datapack(
            tmp_path / "own",
            module_id="acme.places",
            entity_rows=[("nuts/DE212", "geo.city", "Our office")],
        )
    )

    with closing(
        compose_base_module_store(domain="geo", loaded_packs=[city, area])
    ) as store:
        assert store.entity_types_by_id({"nuts/DE212"}) == {"nuts/DE212": "geo.admin3"}
        assert store.lookup_name_exact("munich") == ["nuts/DE212"]
        assert store.lookup_code("nuts", "de212") == ["nuts/DE212"]

    with pytest.raises(ModuleConflictError) as error:
        compose_base_module_store(domain="geo", loaded_packs=[own, city, area])
    assert error.value.right_module_id == "acme.places"
    assert error.value.overlapping_entity_ids == ["nuts/DE212"]


def test_within_lists_a_place_of_two_modules_for_either_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    bavaria = ("nuts/DE2", "geo.admin1", "Bavaria")
    packs = [
        _make_datapack(
            tmp_path / module_id,
            module_id=module_id,
            entity_rows=entity_rows,
            relation_rows=[("nuts/DE212", "contained_in", "nuts/DE2")],
            shipped=True,
        )
        for module_id, entity_rows in (
            ("geo.admin3", [bavaria, ("nuts/DE212", "geo.admin3", "Munich")]),
            (
                "geo.cities",
                [("nuts/DE212", "geo.city", "Munich"), ("lyon", "geo.city", "Lyon")],
            ),
        )
    ]
    with (
        Resolver.from_datapacks(datapack_paths=packs) as resolver,
        # An overlay puts another store around the composed one.
        resolver.augment(
            [{"name": "Munich", "alias": "Minga"}],
            link_on=["name"],
            add_aliases="alias",
        ) as augmented,
    ):
        for one in (resolver, augmented):
            for kind in ("geo.admin3", "geo.city"):
                found = one.within("nuts/DE2", entity_type=kind)
                assert [place.entity_id for place in found] == ["nuts/DE212"]
            assert one.within("nuts/DE2", entity_type="geo.admin1") == []

    # The first domain that holds an ID gives its record, and so its types.
    office = _make_datapack(
        tmp_path / "office",
        module_id="acme.offices",
        entity_rows=[("nuts/DE212", "org.office", "Our office")],
        domain="org",
    )
    with Resolver.from_datapacks(datapack_paths=[office, *packs]) as resolver:
        assert resolver.within("nuts/DE2", entity_type="geo.city") == []


def test_cache_hit_returns_identical_entity_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))

    loader = DataPackLoader()
    regions = loader.load(
        _make_datapack(
            tmp_path / "geo_regions",
            module_id="geo.regions",
            entity_rows=[("region/NAM", "geo.region", "North America")],
        )
    )
    countries = loader.load(
        _make_datapack(
            tmp_path / "geo_countries",
            module_id="geo.countries",
            entity_rows=[("country/USA", "geo.country", "United States")],
        )
    )

    store1 = compose_base_module_store(domain="geo", loaded_packs=[regions, countries])
    entities1 = store1.all_entity_ids()
    fts1 = store1.lookup_name_exact("north america")
    store1.close()

    store2 = compose_base_module_store(domain="geo", loaded_packs=[regions, countries])
    assert isinstance(store2, PersistentSQLiteEntityStore), (
        "Cache hit must return PersistentSQLiteEntityStore"
    )
    entities2 = store2.all_entity_ids()
    fts2 = store2.lookup_name_exact("north america")
    store2.close()

    assert entities1 == entities2
    assert fts1 == fts2 == ["region/NAM"]

    # Another version of SQLite writes other bytes, so it builds its own file.
    monkeypatch.setattr(sqlite3, "sqlite_version", "3.99.0")
    store3 = compose_base_module_store(domain="geo", loaded_packs=[regions, countries])
    store3.close()
    assert store1._db_path == store2._db_path != store3._db_path


def test_cache_hit_fts_works(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))

    loader = DataPackLoader()
    pack = loader.load(
        _make_datapack(
            tmp_path / "geo_a",
            module_id="geo.a",
            entity_rows=[("r/A", "geo.region", "Albuquerque")],
        )
    )
    pack2 = loader.load(
        _make_datapack(
            tmp_path / "geo_b",
            module_id="geo.b",
            entity_rows=[("r/B", "geo.region", "Boston")],
        )
    )

    s1 = compose_base_module_store(domain="geo", loaded_packs=[pack, pack2])
    s1.close()

    s2 = compose_base_module_store(domain="geo", loaded_packs=[pack, pack2])
    assert isinstance(s2, PersistentSQLiteEntityStore)
    results = s2.search_fulltext("albuquerque")
    s2.close()
    entity_ids = [r[0] for r in results]
    assert "r/A" in entity_ids


def test_cache_hit_does_not_delete_file_on_close(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))

    loader = DataPackLoader()
    pack_a = loader.load(
        _make_datapack(
            tmp_path / "a",
            module_id="geo.a",
            entity_rows=[("e/A", "geo.x", "Alpha")],
        )
    )
    pack_b = loader.load(
        _make_datapack(
            tmp_path / "b",
            module_id="geo.b",
            entity_rows=[("e/B", "geo.x", "Beta")],
        )
    )

    s1 = compose_base_module_store(domain="geo", loaded_packs=[pack_a, pack_b])
    cache_path = s1._db_path
    s1.close()

    assert cache_path.exists()

    s2 = compose_base_module_store(domain="geo", loaded_packs=[pack_a, pack_b])
    assert s2._db_path == cache_path
    s2.close()

    assert cache_path.exists(), "Cache file deleted on close — must persist"


def test_cache_key_changes_when_datapack_id_changes(
    tmp_path: Path,
) -> None:
    loader = DataPackLoader()
    pack_v1 = loader.load(
        _make_datapack(
            tmp_path / "geo_v1",
            module_id="geo.a",
            datapack_id="geo.a-v1",
            entity_rows=[("e/1", "geo.x", "Old Name")],
        )
    )
    pack_v2 = loader.load(
        _make_datapack(
            tmp_path / "geo_v2",
            module_id="geo.a",
            datapack_id="geo.a-v2",
            entity_rows=[("e/1", "geo.x", "New Name")],
        )
    )

    with pytest.raises(ValueError, match="Duplicate module IDs"):
        compose_base_module_store(domain="geo", loaded_packs=[pack_v1, pack_v2])

    # Need a second pack because single-pack shortcut bypasses key logic.
    filler = loader.load(
        _make_datapack(
            tmp_path / "geo_fill",
            module_id="geo.fill",
            datapack_id="geo.fill-v1",
            entity_rows=[("e/fill", "geo.x", "Filler")],
        )
    )

    key_v1 = _compose_cache_key("geo", [pack_v1, filler])
    key_v2 = _compose_cache_key("geo", [pack_v2, filler])

    assert key_v1 != key_v2, "datapack_id change must produce a different cache key"


def test_composition_stable_across_pack_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cache key describes the same database regardless of build order."""
    loader = DataPackLoader()
    pack_a = loader.load(
        _make_datapack(
            tmp_path / "a",
            module_id="geo.a",
            datapack_id="geo.a-v1",
            entity_rows=[("e/a", "geo.x", "Alpha")],
        )
    )
    pack_b = loader.load(
        _make_datapack(
            tmp_path / "b",
            module_id="geo.b",
            datapack_id="geo.b-v1",
            entity_rows=[("e/b", "geo.x", "Beta")],
        )
    )

    key_ab = _compose_cache_key("geo", [pack_a, pack_b])
    key_ba = _compose_cache_key("geo", [pack_b, pack_a])
    assert key_ab == key_ba, "Cache key must be stable regardless of input order"

    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache-ab"))
    store_ab = compose_base_module_store(domain="geo", loaded_packs=[pack_a, pack_b])
    store_ab.close()

    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache-ba"))
    store_ba = compose_base_module_store(domain="geo", loaded_packs=[pack_b, pack_a])
    store_ba.close()

    assert store_ab._db_path.read_bytes() == store_ba._db_path.read_bytes()


@pytest.mark.parametrize("replacement", [False, True], ids=["copy", "replacement"])
def test_composed_cache_uses_content_instead_of_file_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacement: bool
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    loader = DataPackLoader()
    source = _make_datapack(
        tmp_path / "source",
        module_id="geo.a",
        entity_rows=[("e/a", "geo.x", "Copper Finch")],
    )
    filler = loader.load(
        _make_datapack(
            tmp_path / "filler",
            module_id="geo.b",
            entity_rows=[("e/b", "geo.x", "Other")],
        )
    )
    original = loader.load(source)
    original_key = _compose_cache_key("geo", [original, filler])
    stat = original.db_path.stat()
    if not replacement:
        copy_path = shutil.copytree(source, tmp_path / "copy")
        copy_db = copy_path / original.db_path.name
        os.utime(copy_db, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        assert (
            _compose_cache_key("geo", [loader.load(copy_path), filler]) == original_key
        )
        return

    first_store = compose_base_module_store(
        domain="geo", loaded_packs=[original, filler]
    )
    first_store.close()

    with closing(sqlite3.connect(original.db_path)) as connection, connection:
        connection.execute(
            "UPDATE entities SET canonical_name = 'Silver Foxes', canonical_name_norm = 'silver foxes'"
        )
        connection.execute(
            "UPDATE names SET value = 'Silver Foxes', value_norm = 'silver foxes'"
        )
    os.utime(original.db_path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert original.db_path.stat().st_size == stat.st_size
    assert original.db_path.stat().st_mtime_ns == stat.st_mtime_ns

    new_pack = loader.load(source)
    second_store = compose_base_module_store(
        domain="geo", loaded_packs=[new_pack, filler]
    )
    try:
        assert second_store.lookup_name_exact("silver foxes") == ["e/a"]
        assert second_store.lookup_name_exact("copper finch") == []
    finally:
        second_store.close()


def test_snapshot_rejects_live_wal_at_symlink_target(tmp_path: Path) -> None:
    from resolvekit._core.sqlite_snapshot import SQLiteSnapshot

    db_path = tmp_path / "source.sqlite"
    alias = tmp_path / "alias.sqlite"
    try:
        alias.symlink_to(db_path)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks are unavailable")
    with closing(sqlite3.connect(db_path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE catalogue(value TEXT)")
        writer.commit()
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("INSERT INTO catalogue VALUES ('new')")
        writer.commit()
        with pytest.raises(ValueError, match="active journal"):
            SQLiteSnapshot.capture(alias)


def test_snapshot_rehashes_when_ctime_is_unreliable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from resolvekit._core import sqlite_snapshot

    db_path = tmp_path / "source.sqlite"
    db_path.write_bytes(b"first")
    original = db_path.stat()
    monkeypatch.setattr(sqlite_snapshot, "_RELIABLE_CTIME", False)
    monkeypatch.setattr(
        sqlite_snapshot,
        "file_generation",
        lambda stat: (0, 0, stat.st_size, stat.st_mtime_ns),
    )
    first = sqlite_snapshot.SQLiteSnapshot.capture(db_path)

    db_path.write_bytes(b"other")
    os.utime(db_path, ns=(original.st_atime_ns, original.st_mtime_ns))
    second = sqlite_snapshot.SQLiteSnapshot.capture(db_path)

    assert first.digest != second.digest


def test_composition_does_not_publish_if_a_source_changes_during_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from resolvekit._core.store import composed_sqlite

    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    loader = DataPackLoader()
    packs = [
        loader.load(
            _make_datapack(
                tmp_path / label,
                module_id=f"geo.{label}",
                entity_rows=[(f"e/{label}", "geo.x", label)],
            )
        )
        for label in ("alpha", "beta")
    ]
    compose = composed_sqlite._build_composed_db

    def change_after_copy(*args, **kwargs):
        result = compose(*args, **kwargs)
        with closing(sqlite3.connect(packs[0].db_path)) as writer, writer:
            writer.execute("UPDATE names SET value = 'gamma'")
        return result

    monkeypatch.setattr(composed_sqlite, "_build_composed_db", change_after_copy)
    with pytest.raises(ValueError, match="changed since verification"):
        compose_base_module_store(domain="geo", loaded_packs=packs)
    assert list((tmp_path / "cache" / "composed").iterdir()) == []


def test_pack_open_keeps_a_legacy_relation_expiration(tmp_path: Path) -> None:
    pack_path = _make_datapack(
        tmp_path / "legacy",
        module_id="geo.legacy",
        entity_rows=[("e/a", "geo.x", "Alpha"), ("e/b", "geo.x", "Beta")],
        relation_rows=[("e/a", "member_of", "e/b")],
    )
    db_path = pack_path / "entities.sqlite"
    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute("ALTER TABLE relations ADD COLUMN valid_until TEXT")
        connection.execute("UPDATE relations SET valid_until = '2025-01-01'")
    data = db_path.read_bytes()
    pack = DataPackLoader().load(pack_path)
    store = compose_base_module_store(domain="geo", loaded_packs=[pack])
    try:
        assert store.get_relations_as_of("e/a", "member_of", date(2024, 1, 1)) == [
            "e/b"
        ]
        assert store.get_relations_as_of("e/a", "member_of", date(2025, 1, 1)) == []
        assert (
            store.get_reverse_relations("e/b", "member_of", as_of=date(2025, 1, 1))
            == []
        )
        assert (
            store.bulk_get_entities(["e/a"])["e/a"].relations[0].valid_until
            == "2025-01-01"
        )
    finally:
        store.close()
    assert db_path.read_bytes() == data


@pytest.mark.parametrize("damage_first", [False, True])
def test_concurrent_builds_do_not_corrupt_cache(
    damage_first: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent writes to the same cache slot via os.replace are race-safe."""
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))

    loader = DataPackLoader()
    pack_a = loader.load(
        _make_datapack(
            tmp_path / "a",
            module_id="geo.a",
            entity_rows=[("e/A", "geo.x", "Alpha")],
        )
    )
    pack_b = loader.load(
        _make_datapack(
            tmp_path / "b",
            module_id="geo.b",
            entity_rows=[("e/B", "geo.x", "Beta")],
        )
    )

    if damage_first:
        with closing(
            compose_base_module_store(domain="geo", loaded_packs=[pack_a, pack_b])
        ) as initial:
            damaged = initial._db_path
        damaged.write_bytes(b"broken")

    stores: list[SQLiteEntityStore] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def _build() -> None:
        try:
            s = compose_base_module_store(domain="geo", loaded_packs=[pack_a, pack_b])
            with lock:
                stores.append(s)
        except Exception as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=_build) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Concurrent build raised: {errors}"
    assert len(stores) == 4

    for s in stores:
        assert s.all_entity_ids() == {"e/A", "e/B"}
        s.close()

    from resolvekit._core.store.composed_sqlite import (
        _cache_path_for_key,
        _compose_cache_key,
    )

    cache_path = _cache_path_for_key(_compose_cache_key("geo", [pack_a, pack_b]))
    assert cache_path.exists()
    if damage_first:
        assert cache_path == damaged
        assert cache_path.read_bytes() != b"broken"
        assert len(list(cache_path.parent.parent.glob("*.invalid-*"))) == 1


@pytest.mark.parametrize("large", [False, True])
def test_a_composition_without_a_cache_is_in_memory_unless_it_is_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, large: bool
) -> None:
    # No user can write below a file, and root can write to a read-only folder.
    cache_dir = tmp_path / "file" / "cache"
    cache_dir.parent.write_text("")

    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))

    loader = DataPackLoader()
    pack_a = loader.load(
        _make_datapack(
            tmp_path / "a",
            module_id="geo.a",
            entity_rows=[("e/A", "geo.x", "Alpha")],
        )
    )
    pack_b = loader.load(
        _make_datapack(
            tmp_path / "b",
            module_id="geo.b",
            entity_rows=[("e/B", "geo.x", "Beta")],
        )
    )

    temporary = tmp_path / "temporary"
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    packs = [pack_a, pack_b]
    if large:
        monkeypatch.setattr(memory_database, "_MEMORY_MAX_BYTES", 0)
        with pytest.raises(
            OSError, match="1 MB in a writable temporary directory"
        ) as refused:
            compose_base_module_store(domain="geo", loaded_packs=packs)
        # A worker process sends the error to its parent.
        received = pickle.loads(pickle.dumps(refused.value))
        assert type(received) is type(refused.value)
        assert "1 MB in a writable temporary directory" in str(received)
        temporary.mkdir()
        with closing(sqlite3.connect(pack_b.db_path)) as database:
            database.execute("ALTER TABLE relations RENAME TO other")
        broken = [pack_a, loader.load(tmp_path / "b")]
        with pytest.raises(sqlite3.OperationalError, match="relations"):
            compose_base_module_store(domain="geo", loaded_packs=broken)
        with closing(sqlite3.connect(pack_b.db_path)) as database:
            database.execute("ALTER TABLE other RENAME TO relations")
        packs = [pack_a, loader.load(tmp_path / "b")]
    with closing(compose_base_module_store(domain="geo", loaded_packs=packs)) as store:
        assert store.all_entity_ids() == {"e/A", "e/B"}
        assert store.lookup_name_exact("beta") == ["e/B"]
        assert temporary.exists() == large
        digest = store._snapshot.digest
    if large:
        assert list(temporary.iterdir()) == []
    # Fingerprints compare the digests, so each place must give the same database.
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    with closing(compose_base_module_store(domain="geo", loaded_packs=packs)) as store:
        assert isinstance(store, PersistentSQLiteEntityStore)
        assert store._snapshot.digest == digest


from resolvekit._core.store.sqlite import SQLiteEntityStore  # noqa: E402


@pytest.mark.parametrize("damage", ["db", "manifest", "missing"])
def test_corrupt_composition_is_repaired_once(tmp_path, monkeypatch, damage):
    from resolvekit._core.store import composed_sqlite

    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    packs = [
        DataPackLoader().load(
            _make_datapack(
                tmp_path / name,
                module_id=f"geo.{name}",
                entity_rows=[(f"e/{name}", "geo.x", name)],
            )
        )
        for name in ("alpha", "beta")
    ]

    def open_store():
        return compose_base_module_store(domain="geo", loaded_packs=packs)

    with closing(open_store()) as store:
        path = store._db_path
    manifest = path.with_name("cache.json")
    if damage == "db":
        path.write_bytes(b"damaged")
    elif damage == "manifest":
        manifest.write_text("{", encoding="utf-8")
    else:
        manifest.unlink()

    # A live journal prevents quarantine. An empty, finalized one permits it.
    journal = path.with_name("entities.sqlite-wal")
    journal.write_bytes(b"active")
    with closing(open_store()) as busy:
        assert isinstance(busy, TemporarySQLiteEntityStore)
        assert busy.lookup_name_exact("beta") == ["e/beta"]
    assert not busy._db_path.parent.exists()
    assert not list(path.parent.parent.glob("*.tmp.*"))
    journal.write_bytes(b"")

    # A busy repair never delays readers or moves the entry under its owner.
    with closing(sqlite3.connect(path.parent.with_suffix(".repair-lock"))) as peer:
        peer.execute("BEGIN IMMEDIATE")
        with closing(open_store()) as temporary:
            assert isinstance(temporary, TemporarySQLiteEntityStore)
            assert temporary.lookup_name_exact("beta") == ["e/beta"]
        assert not list(path.parent.parent.glob("*.invalid-*"))

    # A peer checking the entry briefly blocks the move on Windows.
    real_rename = Path.rename
    blocked = []

    def rename_once_free(self, target):
        if len(blocked) < 2:
            blocked.append(self)
            raise PermissionError(13, "file in use", str(self))
        return real_rename(self, target)

    monkeypatch.setattr(composed_sqlite, "_RENAME_RETRY_SECONDS", 0)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", rename_once_free)
        repaired = open_store()
    assert blocked == [path.parent, path.parent]
    with closing(repaired):
        assert isinstance(repaired, PersistentSQLiteEntityStore)
        assert repaired._db_path == path
        assert repaired.lookup_name_exact("beta") == ["e/beta"]

    def unexpected_rebuild(**kwargs):
        pytest.fail("the repaired cache should serve subsequent requests")

    monkeypatch.setattr(composed_sqlite, "_build_composed_db", unexpected_rebuild)
    with closing(open_store()) as reopened:
        assert reopened.lookup_name_exact("alpha") == ["e/alpha"]


@pytest.mark.parametrize("duplicate_last", [False, True])
def test_composition_beyond_sqlite_attachment_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    duplicate_last: bool,
) -> None:
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))
    loader = DataPackLoader()
    packs = [
        loader.load(
            _make_datapack(
                tmp_path / str(i),
                module_id=f"geo.module{i:02}",
                entity_rows=[
                    (
                        "e/0" if duplicate_last and i == 11 else f"e/{i}",
                        "geo.region",
                        f"Region {i}",
                    )
                ],
                relation_rows=[("e/0", "contained_in", "e/11")] if i == 0 else None,
            )
        )
        for i in range(12)
    ]

    if duplicate_last:
        with pytest.raises(ModuleConflictError):
            compose_base_module_store(domain="geo", loaded_packs=packs)
        assert not list(cache_dir.rglob("entities.sqlite"))
        return

    for _ in range(2):
        with closing(
            compose_base_module_store(domain="geo", loaded_packs=packs)
        ) as store:
            assert store.get_relations("e/0", "contained_in") == ["e/11"]
            assert store.get_entity("e/11") is not None
            assert store.search_fulltext("region 11")[0][0] == "e/11"


def _load_pair(tmp_path: Path) -> list[LoadedDataPack]:
    """Two packs that both hold rows of ``e/alpha``, in an order of their own."""
    loader = DataPackLoader()
    return [
        loader.load(
            _make_datapack(
                tmp_path / name,
                module_id=f"geo.{name}",
                entity_rows=[(f"e/{name}", "geo.x", name)],
                relation_rows=relations,
                code_rows=codes,
            )
        )
        for name, relations, codes in (
            (
                "alpha",
                [
                    ("e/alpha", "part_of", "e/z"),
                    ("e/alpha", "contained_in", "e/c"),
                    ("e/alpha", "contained_in", "e/b"),
                ],
                [("e/alpha", "iso", "Old"), ("e/alpha", "abc", "Kept")],
            ),
            (
                "beta",
                [("e/alpha", "contained_in", "e/a")],
                [("e/beta", "iso", "New"), ("e/alpha", "iso", "New")],
            ),
        )
    ]


def test_related_rows_keep_their_order_and_the_last_code_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    packs = _load_pair(tmp_path)
    # These packs have no relation indexes, so one opened alone keeps its row order.
    # A composed database sorts by type first.
    contained = [("contained_in", "e/c"), ("contained_in", "e/b")]
    part = ("part_of", "e/z")
    for selected, relations, code in (
        (packs[:1], [part, *contained], "Old"),
        (packs, [*contained, ("contained_in", "e/a"), part], "New"),
    ):
        with closing(
            compose_base_module_store(domain="geo", loaded_packs=selected)
        ) as store:
            entity = store.get_entity("e/alpha")
            assert entity is not None
            assert [
                (row.relation_type, row.target_id) for row in entity.relations
            ] == relations
            assert entity.codes_dict == {"abc": "Kept", "iso": code}
            assert store.code_systems() == {"abc", "iso"}

    with closing(compose_base_module_store(domain="geo", loaded_packs=packs)) as store:
        assert store.lookup_code("iso", "old") == []
        assert store.lookup_code("iso", "new") == ["e/alpha", "e/beta"]
        assert store.lookup_code_any("new") == [("e/alpha", "iso"), ("e/beta", "iso")]


@pytest.mark.parametrize("listed", [["from.manifest"], None, "iso", [1]])
def test_code_systems_come_from_the_manifest_when_it_lists_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listed: object
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    packs = _load_pair(tmp_path)
    with closing(compose_base_module_store(domain="geo", loaded_packs=packs)) as store:
        path = store._db_path.with_name("cache.json")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["code_systems"] == ["abc", "iso"]
    manifest["code_systems"] = listed
    path.write_text(json.dumps(manifest), encoding="utf-8")

    with closing(compose_base_module_store(domain="geo", loaded_packs=packs)) as store:
        expected = {"from.manifest"} if listed == ["from.manifest"] else {"abc", "iso"}
        assert store.code_systems() == expected


@pytest.mark.parametrize("failure", ["directory", "full", "conflict", "changed"])
def test_a_build_moves_to_the_temporary_directory_only_when_the_cache_is_at_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from resolvekit._core.store import composed_sqlite

    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))
    monkeypatch.setattr(memory_database, "_MEMORY_MAX_BYTES", 0)
    packs = _load_pair(tmp_path)
    if failure == "directory":
        cache_dir.write_bytes(b"a file where the directory belongs")
    if failure == "conflict":
        packs[1] = DataPackLoader().load(
            _make_datapack(
                tmp_path / "conflict",
                module_id="geo.conflict",
                entity_rows=[("e/alpha", "geo.x", "Alpha")],
            )
        )

    builds = []
    rebuild = composed_sqlite._create_tables

    def fail_in_cache(conn: sqlite3.Connection) -> list[str]:
        file = Path(conn.execute("PRAGMA database_list").fetchone()[2])
        builds.append(file.is_relative_to(cache_dir))
        if failure == "changed":
            with closing(sqlite3.connect(packs[0].db_path)) as writer, writer:
                writer.execute("UPDATE names SET value = 'gamma'")
        if failure in ("full", "changed") and builds[-1]:
            conn.execute("PRAGMA max_page_count=1")
        return rebuild(conn)

    monkeypatch.setattr(composed_sqlite, "_create_tables", fail_in_cache)
    if failure in ("conflict", "changed"):
        error = ModuleConflictError if failure == "conflict" else ValueError
        with pytest.raises(error):
            compose_base_module_store(domain="geo", loaded_packs=packs)
        assert builds == [True]
    else:
        with closing(
            compose_base_module_store(domain="geo", loaded_packs=packs)
        ) as store:
            assert isinstance(store, TemporarySQLiteEntityStore)
            assert store.lookup_name_exact("beta") == ["e/beta"]
            assert store.code_systems() == {"abc", "iso"}
        assert not store._db_path.parent.exists()
        assert builds == ([False] if failure == "directory" else [True, False])
    if failure != "directory":
        assert list((cache_dir / "composed").iterdir()) == []


@pytest.mark.parametrize("cached", [False, True])
def test_only_abandoned_builds_are_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cached: bool
) -> None:
    root = tmp_path / "cache" / "composed"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    packs = _load_pair(tmp_path)
    if cached:
        compose_base_module_store(domain="geo", loaded_packs=packs).close()

    old = time.time() - 2 * 24 * 60 * 60

    def entry(name: str) -> Path:
        database = root / name / "entities.sqlite"
        database.parent.mkdir(parents=True)
        database.write_bytes(b"partial")
        for path in (database, database.parent):
            os.utime(path, (old, old))
        return database

    abandoned = entry("another-key.tmp.killed")
    abandoned.parent.with_name(f"{abandoned.parent.name}.lock").touch()
    (root / "another-key.tmp.gone.lock").touch()
    active = entry("another-key.tmp.active")
    os.utime(active)
    older_format = entry("another-key")

    compose_base_module_store(domain="geo", loaded_packs=packs).close()
    assert not abandoned.parent.exists()
    assert not list(root.glob("*.lock"))
    assert active.is_file()
    assert older_format.is_file()


def test_a_build_that_cannot_be_published_is_served_where_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No copy is made, because the disk may be full by then."""
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))
    packs = _load_pair(tmp_path)

    def blocked(source: str | Path, *_: object, **__: object) -> None:
        raise PermissionError(source)

    def full(*_: object, **__: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        # On Windows, a virus scanner can block moving and deleting a new file.
        for name in ("replace", "rename", "unlink"):
            patch.setattr(os, name, blocked)
        for name in ("copyfile", "copyfileobj", "move"):
            patch.setattr(shutil, name, full)
        store = compose_base_module_store(domain="geo", loaded_packs=packs)

    with closing(store):
        assert isinstance(store, TemporarySQLiteEntityStore)
        stage = store._db_path.parent
        assert stage.is_relative_to(cache_dir)
        old = time.time() - 2 * 24 * 60 * 60
        for path in (*stage.iterdir(), stage):
            os.utime(path, (old, old))
        # Another process opening the same packs publishes its own build.
        opened = subprocess.run(
            [sys.executable, "-c", _OPEN_PACKS, *(str(p.db_path) for p in packs)],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
        assert opened.stdout.split() == ["PersistentSQLiteEntityStore"], opened.stderr
        assert store.lookup_name_exact("beta") == ["e/beta"]
        with sqlite3.connect(store._db_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM entities").fetchone() == (2,)
        conn.close()
    assert [path.suffix for path in (cache_dir / "composed").iterdir()] == [""]


_OPEN_PACKS = """
import sys
from pathlib import Path
from resolvekit._core.datapack import DataPackLoader
from resolvekit._core.store.composed_sqlite import compose_base_module_store
packs = [DataPackLoader().load(Path(path).parent) for path in sys.argv[1:]]
store = compose_base_module_store(domain="geo", loaded_packs=packs)
print(type(store).__name__)
store.close()
"""


@pytest.mark.parametrize(
    ("options", "targets"),
    [("", ["e/z", "e/c", "e/b"]), (" WITHOUT ROWID", ["e/b", "e/c", "e/z"])],
)
def test_a_pack_without_relation_indexes_keeps_its_order(
    tmp_path: Path, options: str, targets: list[str]
) -> None:
    [pack, _] = _load_pair(tmp_path)
    key = ", PRIMARY KEY (entity_id, relation_type, target_id)" if options else ""
    with closing(sqlite3.connect(pack.db_path)) as conn, conn:
        conn.executescript(
            f"CREATE TABLE copy (entity_id, relation_type, target_id{key}){options};"
            "INSERT INTO copy"
            " SELECT entity_id, relation_type, target_id FROM relations ORDER BY rowid;"
            "DROP TABLE relations; ALTER TABLE copy RENAME TO relations;"
        )
    with closing(SQLiteEntityStore(pack.db_path)) as store:
        entity = store.get_entity("e/alpha")
    assert entity is not None
    assert [row.target_id for row in entity.relations] == targets


def test_composed_full_text_index_covers_short_prefixes(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    store = compose_base_module_store(domain="geo", loaded_packs=_load_pair(tmp_path))
    with closing(store), closing(sqlite3.connect(store._db_path)) as conn:
        (sql,) = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'names_fts'"
        ).fetchone()
    assert "prefix='1 2'" in sql
