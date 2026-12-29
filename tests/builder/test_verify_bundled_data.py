"""Tests for run() in scripts/release/verify_bundled_data.py."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.release.verify_bundled_data import VerifySettings, run


def _make_sqlite(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.close()


def test_run_strict_checksum_mismatch_exits_1(tmp_path: Path, monkeypatch) -> None:
    import scripts.release.verify_bundled_data as mod

    # module_id_to_suffix("geo.countries") → "countries", so the dir is geo/countries/
    sqlite_path = tmp_path / "geo" / "countries" / "store.sqlite"
    _make_sqlite(sqlite_path)

    manifest = {
        "modules": [
            {
                "module_id": "geo.countries",
                "distribution": "bundled",
                "domain": "geo",
                "store_file": "store.sqlite",
                "checksums": {"sqlite": "deadbeef" * 8},
            }
        ]
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    monkeypatch.setattr(mod, "MANIFEST_PATH", manifest_path)
    monkeypatch.setattr(mod, "DATA_ROOT", tmp_path)
    # A BUILDER_DATA with no YAMLs disables the freshness checks.
    monkeypatch.setattr(mod, "BUILDER_DATA", tmp_path / "no_yamls")

    with pytest.raises(SystemExit) as exc_info:
        run(settings=VerifySettings(strict=True))

    assert exc_info.value.code == 1


def test_run_non_strict_missing_manifest_exits_0(tmp_path: Path, monkeypatch) -> None:
    """Without strict, a missing manifest only warns."""
    import scripts.release.verify_bundled_data as mod

    monkeypatch.setattr(mod, "MANIFEST_PATH", tmp_path / "nonexistent.json")

    with pytest.raises(SystemExit) as exc_info:
        run(settings=VerifySettings(strict=False))

    assert exc_info.value.code == 0


def test_run_strict_missing_manifest_exits_1(tmp_path: Path, monkeypatch) -> None:
    import scripts.release.verify_bundled_data as mod

    monkeypatch.setattr(mod, "MANIFEST_PATH", tmp_path / "nonexistent.json")

    with pytest.raises(SystemExit) as exc_info:
        run(settings=VerifySettings(strict=True))

    assert exc_info.value.code == 1


def test_run_checksum_match_exits_0(tmp_path: Path, monkeypatch) -> None:
    import scripts.release.verify_bundled_data as mod
    from resolvekit.builder.utils import sha256_file

    # module_id_to_suffix("geo.countries") → "countries", so the dir is geo/countries/
    sqlite_path = tmp_path / "geo" / "countries" / "store.sqlite"
    _make_sqlite(sqlite_path)
    checksum = sha256_file(sqlite_path)

    manifest = {
        "modules": [
            {
                "module_id": "geo.countries",
                "distribution": "bundled",
                "domain": "geo",
                "store_file": "store.sqlite",
                "checksums": {"sqlite": checksum},
            }
        ]
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    monkeypatch.setattr(mod, "MANIFEST_PATH", manifest_path)
    monkeypatch.setattr(mod, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(mod, "BUILDER_DATA", tmp_path / "no_yamls")

    run(settings=VerifySettings(strict=False))

    # The same run fails when the group file differs from its snapshots.
    from resolvekit.builder import group_snapshots

    edited = tmp_path / "groups.json"
    edited.write_bytes(group_snapshots.CATALOGUE_PATH.read_bytes() + b" ")
    monkeypatch.setattr(
        mod,
        "catalogue_is_current",
        lambda: group_snapshots.catalogue_is_current(edited),
    )
    with pytest.raises(SystemExit) as exc_info:
        run(settings=VerifySettings(strict=False))
    assert exc_info.value.code == 1
