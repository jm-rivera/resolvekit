"""Bounds on how often pack databases and the composed cache are hashed."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from resolvekit._core import remote, sqlite_snapshot
from resolvekit._core.datapack import (
    NORMALIZER_VERSION,
    ArtifactFile,
    DataPackLoader,
    LoadedDataPack,
)
from resolvekit._core.store import composed_sqlite
from resolvekit._core.store.composed_sqlite import (
    PersistentSQLiteEntityStore,
    compose_base_module_store,
)

_HASHERS = (
    (hashlib, "file_digest"),
    (remote, "_chunked_sha256"),
    (remote, "_file_digest"),
)


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    _new_process()
    yield
    _new_process()


def _new_process() -> None:
    sqlite_snapshot._verified_digests.clear()
    remote._verified_digests.clear()


def _forbid_hashing(
    monkeypatch: pytest.MonkeyPatch, *, allow_sidecar_check: bool = False
) -> None:
    # AssertionError escapes the cache's OSError/ValueError fallbacks.
    def refuse(*args: object, **kwargs: object) -> str:
        raise AssertionError("hashed a file")

    for owner, name in _HASHERS[:2] if allow_sidecar_check else _HASHERS:
        monkeypatch.setattr(owner, name, refuse)


def _count_hashing(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    hashed: list[Path] = []
    real_file_digest = hashlib.file_digest
    real_chunked = remote._chunked_sha256

    def counting_file_digest(stream: BinaryIO, digest: str) -> Any:
        hashed.append(Path(stream.name).resolve())
        return real_file_digest(stream, digest)

    def counting_chunked(path: Path) -> str:
        hashed.append(path.resolve())
        return real_chunked(path)

    monkeypatch.setattr(hashlib, "file_digest", counting_file_digest)
    monkeypatch.setattr(remote, "_chunked_sha256", counting_chunked)
    return hashed


def _write_db(path: Path, name: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE entities (
                entity_id TEXT PRIMARY KEY, entity_type TEXT NOT NULL,
                canonical_name TEXT NOT NULL, canonical_name_norm TEXT NOT NULL,
                valid_from TEXT, valid_until TEXT
            );
            CREATE TABLE names (
                entity_id TEXT NOT NULL, name_kind TEXT NOT NULL,
                value TEXT NOT NULL, value_norm TEXT NOT NULL,
                lang TEXT, is_preferred INTEGER DEFAULT 0
            );
            CREATE TABLE codes (
                entity_id TEXT NOT NULL, system TEXT NOT NULL,
                value TEXT NOT NULL, value_norm TEXT NOT NULL,
                PRIMARY KEY (entity_id, system)
            );
            CREATE TABLE relations (
                entity_id TEXT NOT NULL, relation_type TEXT NOT NULL,
                target_id TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);
            """
        )
        conn.execute(
            "INSERT INTO entities VALUES (?, 'geo.x', ?, ?, NULL, NULL)",
            (f"e/{name}", name, name),
        )
        conn.execute(
            "INSERT INTO names VALUES (?, 'canonical', ?, ?, 'en', 1)",
            (f"e/{name}", name, name),
        )
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _metadata(name: str, **extra: object) -> dict[str, object]:
    return {
        "datapack_id": f"geo.{name}-v1",
        "module_id": f"geo.{name}",
        "domain_pack_id": "geo",
        "entity_schema_version": "1.0",
        "feature_schema_version": "geo.features.v1",
        "normalizer_version": NORMALIZER_VERSION,
        "build_timestamp": "2024-01-01T00:00:00Z",
        **extra,
    }


def _bundled_pack(root: Path, name: str) -> Path:
    directory = root / name
    digest = _write_db(directory / "entities.sqlite", name)
    (directory / "metadata.json").write_text(
        json.dumps(_metadata(name, checksums={"sqlite": digest}))
    )
    return directory


def _remote_pack(root: Path, name: str) -> tuple[Path, Path]:
    """Return the package directory and the downloaded SQLite file."""
    module_id = f"geo.{name}"
    cached_db = remote._module_cache_dir(module_id) / "entities.sqlite"
    digest = _write_db(cached_db, name)
    spec = {
        "url": f"https://example.invalid/{name}.sqlite.gz",
        "sha256": digest,
        "gz_sha256": "0" * 64,
    }
    package = root / name
    package.mkdir(parents=True)
    (package / "metadata.json").write_text(
        json.dumps(
            _metadata(name, distribution="remote", remote_artifacts={"sqlite": spec})
        )
    )
    return package, cached_db


def _compose(packs: list[LoadedDataPack]) -> PersistentSQLiteEntityStore:
    store = compose_base_module_store(domain="geo", loaded_packs=packs)
    assert isinstance(store, PersistentSQLiteEntityStore)
    return store


def _load(paths: list[Path]) -> list[LoadedDataPack]:
    return [DataPackLoader().load(path) for path in paths]


@pytest.mark.skipif(
    not sqlite_snapshot._RELIABLE_CTIME,
    reason="Windows ctime records creation only, so every open re-reads the file",
)
def test_reopen_trusts_recorded_digests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundled = [_bundled_pack(tmp_path, name) for name in ("alpha", "beta")]
    remote_paths = [_remote_pack(tmp_path, name)[0] for name in ("gamma", "delta")]
    for paths in (bundled, remote_paths):
        with closing(_compose(_load(paths))) as store:
            store.lookup_name_exact("alpha")

    with monkeypatch.context() as patch:
        _forbid_hashing(patch)
        with closing(_compose(_load(bundled))) as store:
            assert store.lookup_name_exact("beta") == ["e/beta"]

    # A new process validates bundled checksums once and then
    # trusts the composed cache's manifest.
    _new_process()
    packs = _load(bundled)
    for pack in packs:
        assert pack.content
    with monkeypatch.context() as patch:
        _forbid_hashing(patch)
        with closing(_compose(packs)) as store:
            assert store.lookup_name_exact("alpha") == ["e/alpha"]

    # Remote packs and their composition open from sidecar and manifest alone.
    # ``_file_digest`` stays live because it is the sidecar check itself.
    _new_process()
    with monkeypatch.context() as patch:
        _forbid_hashing(patch, allow_sidecar_check=True)
        with closing(_compose(_load(remote_paths))) as store:
            assert store.lookup_name_exact("gamma") == ["e/gamma"]


def test_changed_generation_rehashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = [_remote_pack(tmp_path, name) for name in ("alpha", "beta")]
    with closing(_compose(_load([package for package, _ in paths]))) as store:
        composed = store._db_path

    _new_process()
    for path in (paths[0][1], composed):
        info = path.stat()
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
    hashed = _count_hashing(monkeypatch)
    with closing(_compose(_load([package for package, _ in paths]))) as store:
        assert store._db_path == composed
    assert sorted(hashed) == sorted([paths[0][1].resolve(), composed.resolve()])


def test_remote_sqlite_is_hashed_once_per_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package, cached_db = _remote_pack(tmp_path, "alpha")
    hashed = _count_hashing(monkeypatch)
    for _ in range(2):
        pack = DataPackLoader().load(package)
        assert pack.content
        compose_base_module_store(domain="geo", loaded_packs=[pack]).close()
    assert hashed == [cached_db.resolve()]


def test_artifact_generation_without_ctime_reads_stat_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sqlite_snapshot, "_RELIABLE_CTIME", False)
    directory = tmp_path / "alpha"
    _write_db(directory / "entities.sqlite", "alpha")
    (directory / "model.txt").write_text("model", encoding="utf-8")
    (directory / "metadata.json").write_text(
        json.dumps(_metadata("alpha", artifacts={"model": "model.txt"}))
    )
    _forbid_hashing(monkeypatch)
    pack = DataPackLoader().load(directory)
    pack.assert_artifacts_unchanged()


@pytest.mark.parametrize("damage", ["garbage", "file"])
def test_invalid_cache_entry_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    packs = _load([_bundled_pack(tmp_path, name) for name in ("alpha", "beta")])
    with closing(_compose(packs)) as store:
        entry = store._db_path.parent
    if damage == "garbage":
        (entry / "entities.sqlite").write_bytes(b"garbage")
        (entry / "cache.json").write_text("{}", encoding="utf-8")
    else:
        shutil.rmtree(entry)
        entry.write_bytes(b"garbage")

    with closing(_compose(packs)) as store:
        assert store._db_path.parent == entry
        assert store.lookup_name_exact("alpha") == ["e/alpha"]

    def unexpected_rebuild(**kwargs: object) -> None:
        pytest.fail("the replaced entry should serve the next build")

    monkeypatch.setattr(composed_sqlite, "_build_composed_db", unexpected_rebuild)
    with closing(_compose(packs)) as store:
        assert store.lookup_name_exact("beta") == ["e/beta"]


@pytest.mark.skipif(
    not sqlite_snapshot._RELIABLE_CTIME, reason="the digest memo is off here"
)
def test_digest_memo_keeps_only_the_newest_paths(tmp_path: Path) -> None:
    paths = []
    for index in range(sqlite_snapshot._VERIFIED_DIGESTS_MAX + 1):
        path = tmp_path / f"store{index}.db"
        path.write_bytes(b"x")
        sqlite_snapshot.SQLiteSnapshot.capture(path)
        paths.append(path.resolve())

    assert list(sqlite_snapshot._verified_digests) == paths[1:]


def test_a_hard_link_does_not_count_as_a_change(tmp_path: Path) -> None:
    """Installing the same wheel in another uv environment links to its files."""
    directory = tmp_path / "alpha"
    _write_db(directory / "entities.sqlite", "alpha")
    (directory / "model.txt").write_text("model", encoding="utf-8")
    (directory / "metadata.json").write_text(
        json.dumps(_metadata("alpha", artifacts={"model": "model.txt"}))
    )
    pack = DataPackLoader().load(directory)
    assert pack.content
    assert pack.verified_artifact("model").digest
    for path in list(directory.iterdir()):
        os.link(path, tmp_path / path.name)
    pack.assert_unchanged()
    pack.assert_artifacts_unchanged()


@pytest.mark.skipif(
    not sqlite_snapshot._RELIABLE_CTIME,
    reason="Windows ctime records creation only, so every open re-reads the file",
)
def test_an_observed_file_changed_behind_its_mtime_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "entities.sqlite"
    path.write_bytes(b"first")
    info = path.stat()
    snapshot = sqlite_snapshot.SQLiteSnapshot.capture(path)
    artifact = ArtifactFile.observe(path)
    assert artifact.digest == snapshot.digest
    path.write_bytes(b"other")
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    for observed in (snapshot, artifact):
        with pytest.raises(ValueError, match="changed"):
            observed.assert_unchanged()
