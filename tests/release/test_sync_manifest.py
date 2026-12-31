"""Tests for scripts/release/sync_manifest.py."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from resolvekit.builder.module_catalog import module_entry
from scripts.data_maintenance import build_other_meanings
from scripts.release import sync_manifest
from scripts.release.sync_manifest import SyncManifestSettings, run

# The catalogue names types for it that no record has.
_BUNDLED = "org.companies"
_REMOTE = "geo.admin1"


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Copy one bundled and one remote pack, and write their manifest."""
    for module_id in (_BUNDLED, _REMOTE):
        folder = Path(*module_id.split("."))
        shutil.copytree(sync_manifest.DATA_ROOT / folder, tmp_path / folder)
    monkeypatch.setattr(sync_manifest, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(sync_manifest, "MANIFEST_PATH", tmp_path / "manifest.json")
    monkeypatch.setattr(
        sync_manifest,
        "catalog_entries",
        lambda: (module_entry(_BUNDLED), module_entry(_REMOTE)),
    )
    # In a checkout with the remote databases built, the copy has them too.
    (tmp_path / "geo" / "admin1" / "entities.sqlite").unlink(missing_ok=True)
    run(settings=SyncManifestSettings())
    return tmp_path


def test_remote_module_without_a_local_database_stays(data_root: Path) -> None:
    manifest = json.loads((data_root / "manifest.json").read_text())
    assert [(row["module_id"], row["entity_types"]) for row in manifest["modules"]] == [
        (_BUNDLED, ["org.company"]),
        (_REMOTE, ["geo.admin1"]),
    ]


@pytest.mark.parametrize(
    "missing",
    [
        "org/companies/metadata.json",
        "org/companies/entities.sqlite",
        "geo/admin1/metadata.json",
    ],
)
def test_missing_file_stops_the_sync(data_root: Path, missing: str) -> None:
    before = (data_root / "manifest.json").read_bytes()
    (data_root / missing).unlink()

    with pytest.raises(FileNotFoundError, match=Path(missing).name):
        run(settings=SyncManifestSettings())

    assert (data_root / "manifest.json").read_bytes() == before


def test_remote_module_without_release_details_stops_the_sync(data_root: Path) -> None:
    path = data_root / "geo" / "admin1" / "metadata.json"
    metadata = json.loads(path.read_text(encoding="utf-8"))
    metadata.update(distribution="bundled", remote_artifacts=None)
    path.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(RuntimeError, match=_REMOTE):
        run(settings=SyncManifestSettings())


def test_unbuilt_module_with_a_pack_stops_the_sync(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sync_manifest, "UNBUILT_MODULE_IDS", frozenset({_BUNDLED}))
    with pytest.raises(RuntimeError, match=_BUNDLED):
        run(settings=SyncManifestSettings())


def test_other_meanings_are_built_only_with_a_current_manifest(
    data_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "other_meanings.json"
    monkeypatch.setattr(build_other_meanings, "OUTPUT", output)
    monkeypatch.setattr(build_other_meanings, "build", lambda cache: {"texts": {}})
    monkeypatch.setattr("sys.argv", ["build_other_meanings"])
    with closing(sqlite3.connect(data_root / "org/companies/entities.sqlite")) as db:
        db.execute("PRAGMA user_version = 99")
        db.commit()

    with pytest.raises(SystemExit, match=r"scripts\.release\.sync_manifest"):
        build_other_meanings.main()
    assert not output.exists()

    run(settings=SyncManifestSettings())
    build_other_meanings.main()
    assert output.exists()
