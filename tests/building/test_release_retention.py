"""Cross-module release review, exercised without a network or release assets."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from resolvekit._core.datapack import DataPackMetadata, RemoteArtifactSpec
from resolvekit._core.linking.retired import RetiredId
from resolvekit.builder.utils import sha256_file
from scripts.release.check_retention import (
    _packs,
    losses,
    lost_rows,
    main,
    unknown_rows,
)


def _store(path: Path, *, changed: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE entities(entity_id, canonical_name, attrs_json);
            CREATE TABLE names(entity_id, value, value_norm);
            CREATE TABLE codes(entity_id, system, value, value_norm);
            INSERT INTO codes VALUES ('b','dcid','B1','b1');
            INSERT INTO entities VALUES ('a','Alpha','{"prominence":0}'), ('b','Beta','{}');
            INSERT INTO names VALUES ('a','A-land','aland'), ('a','ALAND','aland'),
                                     ('a','First','first'), ('b','Beta','beta');
        """)
        if changed:
            db.executescript("""
                DELETE FROM entities WHERE entity_id='b';
                DELETE FROM codes;
                DELETE FROM names WHERE value <> 'ALAND';
                UPDATE entities SET attrs_json='{}', canonical_name=entity_id;
                INSERT INTO entities VALUES ('c','New','{}');
                INSERT INTO names VALUES ('c','First','first');
            """)
    return path


def test_moves_preserve_identity_across_packs(tmp_path: Path) -> None:
    old = _store(tmp_path / "old.sqlite")
    new = _store(tmp_path / "new.sqlite", changed=True)
    assert not list(losses({"admin1": old}, {"countries": old}))
    findings = list(losses({"admin1": old}, {"countries": new}))
    assert [(r["issue"], r["entity_id"], r["previous"]) for r in findings] == [
        ("lost_label", "a", "Alpha"),
        ("lost_name_key", "a", "first"),
        ("lost_prominence", "a", 0),
        ("removed", "b", "Beta"),
    ]
    assert findings[0]["before"] == "admin1" and findings[0]["after"] == "countries"
    # An entity in two packs is lost only if neither pack has it.
    assert not list(losses({"admin1": old}, {"admin1": old, "cities": new}))
    assert not list(losses({"admin1": old}, {"cities": new, "admin1": old}))


def test_a_replaced_id_needs_its_row_and_its_codes(tmp_path: Path) -> None:
    old = {"m": _store(tmp_path / "old.sqlite")}
    new = {"m": _store(tmp_path / "new.sqlite", changed=True)}

    def issues(*removed: str, **retired: RetiredId) -> list[tuple[object, object]]:
        found = losses(old, new, retired=retired, removed=removed, ids_only=True)
        return [(row["issue"], row["entity_id"]) for row in found]

    assert issues() == [("removed", "b")]
    assert issues(b=RetiredId("gone", {})) == [("removed", "b")]
    assert issues(b=RetiredId("c", {})) == [("lost_code", "b")]
    assert issues(b=RetiredId("c", {"dcid": "B1"})) == []
    assert issues("b") == []
    assert issues("a") == [("removed", "b")]


def test_a_row_of_the_table_is_never_removed(tmp_path: Path) -> None:
    table = tmp_path / "retired_ids.json"
    assert lost_rows(table) == []
    table.write_text('{"UN_Children_Fund": {}, "gone": {}}', encoding="utf-8")
    assert lost_rows(table) == ["gone"]


def test_a_row_needs_an_id_of_the_earlier_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = {
        "a": RetiredId("c", {}),
        "gone": RetiredId("c", {}),
        "typo": RetiredId("c", {}),
    }
    monkeypatch.setattr("scripts.release.check_retention.retired_ids", lambda: rows)
    packs = {"m": _store(tmp_path / "old.sqlite")}
    table = tmp_path / "retired_ids.json"
    assert unknown_rows(table, packs) == []
    table.write_text('{"gone": {}}', encoding="utf-8")
    assert unknown_rows(table, packs) == ["typo"]


def test_remote_cache_required_and_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "before"
    cache = tmp_path / "cache"
    path = _store(cache / "geo.admin1" / "entities.sqlite")
    meta = DataPackMetadata(
        datapack_id="example",
        module_id="geo.admin1",
        domain_pack_id="geo",
        entity_schema_version="1.0",
        feature_schema_version="geo.features.v1",
        build_timestamp="2026-01-01T00:00:00Z",
        distribution="remote",
        remote_artifacts={
            "sqlite": RemoteArtifactSpec(
                url="https://example.org/a.gz",
                sha256=sha256_file(path),
                gz_sha256="b" * 64,
                size_mb=1,
            )
        },
    )
    folder = root / "geo" / "admin1"
    folder.mkdir(parents=True)
    meta.to_file(folder / "metadata.json")
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "modules": [
                    {
                        "module_id": "geo.admin1",
                        "distribution": "remote",
                        "remote_artifacts": meta.model_dump()["remote_artifacts"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError):
        _packs(root, None)
    assert _packs(root, cache) == {"geo.admin1": path}
    with pytest.raises(ValueError, match="No data packs"):
        _packs(root, None, bundled_only=True)
    # Published manifest takes precedence over stale on-disk metadata.
    meta.model_copy(
        update={
            "distribution": "bundled",
            "checksums": {"sqlite": "0" * 64},
            "remote_artifacts": None,
        }
    ).to_file(folder / "metadata.json")
    assert _packs(root, cache) == {"geo.admin1": path}
    after = tmp_path / "after"
    new = _store(after / "geo" / "countries" / "entities.sqlite", changed=True)
    meta.model_copy(
        update={
            "module_id": "geo.countries",
            "distribution": "bundled",
            "checksums": {"sqlite": sha256_file(new)},
            "remote_artifacts": None,
        }
    ).to_file(new.parent / "metadata.json")
    (after / "manifest.json").write_text(
        '{"modules":[{"module_id":"geo.countries"}]}', encoding="utf-8"
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["check_retention", str(root), str(after), "--before-cache", str(cache)],
    )
    assert main() == 1
    assert len([json.loads(line) for line in capsys.readouterr().out.splitlines()]) == 4
    (after / "manifest.json").write_text(
        '{"modules":[{"module_id":"geo.retired"}]}', encoding="utf-8"
    )
    from types import SimpleNamespace

    monkeypatch.setattr(
        "scripts.release.check_retention.catalog_entries",
        lambda: [
            SimpleNamespace(module_id="geo.countries"),
            SimpleNamespace(module_id="org.igos"),
        ],
    )
    assert _packs(after, None, build=True) == {"geo.countries": new}
    in_pack = folder / "entities.sqlite"
    path.rename(in_pack)
    assert _packs(root, cache) == {"geo.admin1": in_pack}
    in_pack.rename(path)
    path.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="checksum"):
        _packs(root, cache)
    (root / "manifest.json").write_text(
        '{"modules":[{"module_id":"geo.cities"}]}', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Missing module"):
        _packs(root, cache)


def test_compare_standalone_bytes_and_only_numeric_scores(tmp_path: Path) -> None:
    old = _store(tmp_path / "old.sqlite")
    new = _store(tmp_path / "new.sqlite")
    with closing(sqlite3.connect(new)) as writer:
        writer.execute(
            "UPDATE entities SET attrs_json=json_object('prominence','0') WHERE entity_id='a'"
        )
        writer.execute("DELETE FROM entities WHERE entity_id='b'")
        writer.commit()
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO entities VALUES ('b','Beta','{}')")
        writer.commit()
        findings = list(losses({"old": old}, {"new": new}))
        assert [(row["issue"], row["entity_id"]) for row in findings] == [
            ("lost_prominence", "a"),
            ("removed", "b"),
        ]


def test_key_kept_by_id_valued_name_row_is_not_lost(tmp_path: Path) -> None:
    def store(path: Path, names: list[tuple[str, str]]) -> Path:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE entities(entity_id, canonical_name, attrs_json)")
            db.execute("CREATE TABLE names(entity_id, value, value_norm)")
            db.execute("CREATE TABLE codes(entity_id, system, value, value_norm)")
            db.execute("INSERT INTO entities VALUES ('AdaptationFund','Fund','{}')")
            db.executemany("INSERT INTO names VALUES ('AdaptationFund', ?, ?)", names)
        return path

    before = store(
        tmp_path / "before.sqlite",
        [("AdaptationFund", "adaptationfund"), ("adaptationfund", "adaptationfund")],
    )
    after = store(tmp_path / "after.sqlite", [("AdaptationFund", "adaptationfund")])
    assert not list(losses({"m": before}, {"m": after}))


def test_invalid_manifest_is_not_reported_as_a_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "manifest.json").write_text('{"modules":null}', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["check_retention", str(tmp_path), str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2


def test_reads_a_cache_filled_by_the_downloader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pooch

    from resolvekit._core.remote import download_module_data

    store = _store(tmp_path / "wire.sqlite")
    meta = DataPackMetadata(
        datapack_id="example",
        module_id="geo.admin1",
        domain_pack_id="geo",
        entity_schema_version="1.0",
        feature_schema_version="geo.features.v1",
        build_timestamp="2026-01-01T00:00:00Z",
        distribution="remote",
        remote_artifacts={
            "sqlite": RemoteArtifactSpec(
                url="https://example.org/a.gz",
                sha256=sha256_file(store),
                gz_sha256="b" * 64,
            )
        },
    )
    root = tmp_path / "before"
    folder = root / "geo" / "admin1"
    folder.mkdir(parents=True)
    meta.to_file(folder / "metadata.json")
    (root / "manifest.json").write_text(
        '{"modules":[{"module_id":"geo.admin1"}]}', encoding="utf-8"
    )

    def fake_fetch(fetcher, fname, *, progressbar, processor):
        path = fetcher.path / "a"
        path.write_bytes(store.read_bytes())
        return str(path)

    monkeypatch.setattr(pooch.Pooch, "fetch", fake_fetch)
    cache = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache))
    published = download_module_data(meta)
    # The check reads the cache it is given, not the configured one.
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "unrelated"))
    assert _packs(root, cache) == {"geo.admin1": published / "entities.sqlite"}
