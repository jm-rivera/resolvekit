"""Tests for run() in scripts/release/verify_bundled_data.py."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

import pytest

import scripts.release.verify_bundled_data as mod
from resolvekit.builder import group_snapshots, shared_names
from resolvekit.builder.module_catalog import module_entry
from resolvekit.builder.sqlite import SCHEMA_SQL
from resolvekit.builder.utils import sha256_file
from scripts.release.verify_bundled_data import VerifySettings, run


@pytest.fixture
def entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Return a valid manifest entry, and point the script at its pack."""
    sqlite_path = tmp_path / "geo" / "countries" / "store.sqlite"
    sqlite_path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(sqlite_path)) as db, db:
        db.executescript(SCHEMA_SQL)
        for entity_id, attributes in (("a", None), ("b", '{"lat": 1.5}')):
            _add_entity(db, entity_id, attributes)

    calibrator = sqlite_path.with_name("calibrator.json")
    calibrator.write_text("{}", encoding="utf-8")
    metadata = {
        "artifacts": {"calibrator": calibrator.name},
        "checksums": {"calibrator": sha256_file(calibrator)},
    }
    sqlite_path.with_name("metadata.json").write_text(json.dumps(metadata))

    monkeypatch.setattr(mod, "MANIFEST_PATH", tmp_path / "manifest.json")
    monkeypatch.setattr(mod, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(mod, "BUILDER_DATA", tmp_path)
    monkeypatch.setattr(shared_names, "SHARED_NAMES_YAML", tmp_path / "shared.yaml")
    monkeypatch.setattr(mod, "write_shipped_indexes", lambda root, check: [])
    _write_shared(names={}, codes={})
    _write_source_date(date.today().isoformat())
    monkeypatch.setattr(
        mod, "catalog_entries", lambda: (module_entry("geo.countries"),)
    )
    return {
        "module_id": "geo.countries",
        "distribution": "bundled",
        "domain": "geo",
        "store_file": "store.sqlite",
        "checksums": {"sqlite": sha256_file(sqlite_path)},
    }


def _add_entity(db: sqlite3.Connection, entity_id: str, attributes: str | None) -> None:
    db.execute(
        "INSERT INTO entities VALUES (?, 'geo.country', 'A', 'a', NULL, NULL, ?)",
        (entity_id, attributes),
    )


def _write_manifest(*entries: dict[str, Any]) -> None:
    mod.MANIFEST_PATH.write_text(json.dumps({"modules": entries}), encoding="utf-8")


def _write_source_date(value: str) -> None:
    (mod.BUILDER_DATA / "oecd_dac.yaml").write_text(
        f"generated_from: {{oecd_query_date: {value}}}", encoding="utf-8"
    )


def _write_shared(**sections: Any) -> None:
    shared_names.SHARED_NAMES_YAML.write_text(json.dumps(sections), encoding="utf-8")


def _exit_code() -> int | str | None:
    with pytest.raises(SystemExit) as exc_info:
        run(settings=VerifySettings(strict=False))
    return exc_info.value.code


def test_run_passes_for_a_valid_manifest(entry: dict[str, Any]) -> None:
    _write_manifest(entry)
    run(settings=VerifySettings(strict=False))


def test_run_fails_for_an_old_source_list_only_when_strict(
    entry: dict[str, Any],
) -> None:
    _write_manifest(entry)
    _write_source_date("2000-01-01")
    run(settings=VerifySettings(strict=False))
    with pytest.raises(SystemExit):
        run(settings=VerifySettings(strict=True))


def test_run_fails_without_a_source_list(entry: dict[str, Any]) -> None:
    _write_manifest(entry)
    (mod.BUILDER_DATA / "oecd_dac.yaml").unlink()
    assert _exit_code() == 1


def test_run_fails_when_the_group_file_differs(
    entry: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(entry)
    edited = tmp_path / "groups.json"
    edited.write_bytes(group_snapshots.CATALOGUE_PATH.read_bytes() + b" ")
    monkeypatch.setattr(
        mod,
        "catalogue_is_current",
        lambda: group_snapshots.catalogue_is_current(edited),
    )
    assert _exit_code() == 1


def test_run_fails_when_an_index_of_names_differs(
    entry: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(entry)
    changed = [mod.DATA_ROOT / "names" / "geo.names"]
    monkeypatch.setattr(mod, "write_shipped_indexes", lambda root, check: changed)
    assert _exit_code() == 1


@pytest.mark.usefixtures("entry")
def test_run_fails_without_a_manifest() -> None:
    assert _exit_code() == 1


@pytest.mark.usefixtures("entry")
def test_run_fails_for_a_manifest_with_no_modules() -> None:
    _write_manifest()
    assert _exit_code() == 1


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"checksums": {"sqlite": "deadbeef" * 8}}, id="wrong-checksum"),
        pytest.param({"checksums": {}}, id="no-checksum"),
        pytest.param({"distribution": "other"}, id="unknown-distribution"),
    ],
)
def test_run_fails_for_a_bad_entry(
    entry: dict[str, Any], change: dict[str, Any]
) -> None:
    _write_manifest(entry | change)
    assert _exit_code() == 1


def test_run_fails_for_attributes_with_nan(
    entry: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    sqlite_path = mod.DATA_ROOT / "geo" / "countries" / "store.sqlite"
    with closing(sqlite3.connect(sqlite_path)) as db, db:
        _add_entity(db, "c", '{"lat": NaN}')
    _write_manifest(entry | {"checksums": {"sqlite": sha256_file(sqlite_path)}})
    assert _exit_code() == 1
    assert "attrs_json" in capsys.readouterr().err


def test_run_fails_for_a_row_that_the_entity_model_refuses(
    entry: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    sqlite_path = mod.DATA_ROOT / "geo" / "countries" / "store.sqlite"
    with closing(sqlite3.connect(sqlite_path)) as db, db:
        db.execute("INSERT INTO names VALUES ('b', 'alias', 'A', 'a', 'french', '', 0)")
    _write_manifest(entry | {"checksums": {"sqlite": sha256_file(sqlite_path)}})
    assert _exit_code() == 1
    error = capsys.readouterr().err
    assert "b: names" in error
    assert "lang" in error


def test_run_fails_for_a_name_or_code_of_two_records(
    entry: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    ministries = ["org/oecd:agency:FRA:1", "org/oecd:agency:FRA:2"]
    ministries.append("org/oecd:agency:DEU:1")
    sqlite_path = mod.DATA_ROOT / "geo" / "countries" / "store.sqlite"
    with closing(sqlite3.connect(sqlite_path)) as db, db:
        for entity_id in ministries:
            _add_entity(db, entity_id, None)
        db.executemany(
            "INSERT INTO names VALUES (?, 'alias', ?, ?, 'en', '', 0)",
            [
                ("a", "Middle East", "middle east"),
                ("b", "Middle Éast", "middle éast"),
                # Geo packs store a name with its punctuation, and org packs without.
                ("a", "Iran, Islamic Republic", "iran, islamic republic"),
                ("b", "Iran, Islamic Republic", "iran islamic republic"),
                *((one, "Treasury", "treasury") for one in ministries),
            ],
        )
        db.executemany(
            "INSERT INTO codes VALUES (?, 'iso2', 'FR', 'fr')", [("a",), ("b",)]
        )

    def write_manifest() -> None:
        # Reading a new database can change its file.
        _write_manifest(entry | {"checksums": {"sqlite": sha256_file(sqlite_path)}})

    write_manifest()
    assert _exit_code() == 1
    # Agencies of two donors may have one name.
    lines = capsys.readouterr().err.splitlines()
    expected = [
        ("Iran, Islamic Republic", "a (A)", "b (A)"),
        ("Middle East", "a (A)", "b (A)"),
        ("Treasury", "FRA:1", "FRA:2"),
        ("iso2: fr", "a (A)", "b (A)"),
    ]
    assert len(lines) == len(expected)
    for line, parts in zip(lines, expected, strict=True):
        assert all(part in line for part in parts)
        assert "DEU" not in line

    names = {
        "Iran, Islamic Republic": ["a", "b"],
        "Middle East": ["a", "b"],
        "Treasury": ministries,
    }
    _write_shared(names=names, codes={"iso2": {"FR": ["a", "b"]}})
    write_manifest()
    run(settings=VerifySettings(strict=False))

    # An entry that no record needs any more is a mistake too.
    _write_shared(
        names={**names, "Near East": ["a", "b"]},
        codes={"iso2": {"FR": ["a", "b"], "DE": ["a", "c"]}},
    )
    write_manifest()
    assert _exit_code() == 1
    assert len(capsys.readouterr().err.splitlines()) == 4

    # Of two entries for one name, one could hide the mistakes of the other.
    _write_shared(
        names={"MIDDLE EAST": ["c", "d"], **names},
        codes={"iso2": {"fr": ["c", "d"], "FR": ["a", "b"]}},
    )
    write_manifest()
    assert _exit_code() == 1
    assert len(capsys.readouterr().err.splitlines()) == 2


@pytest.mark.parametrize(
    ("file", "content"),
    [
        pytest.param("calibrator.json", "{ }", id="changed"),
        pytest.param("metadata.json", None, id="no metadata"),
        pytest.param(
            "metadata.json", '{"artifacts": {"c": "calibrator.json"}}', id="no checksum"
        ),
    ],
)
def test_run_fails_for_an_artifact_that_does_not_match(
    entry: dict[str, Any], file: str, content: str | None
) -> None:
    path = mod.DATA_ROOT / "geo" / "countries" / file
    if content is None:
        path.unlink()
    else:
        path.write_text(content, encoding="utf-8")
    _write_manifest(entry)
    assert _exit_code() == 1


def test_run_fails_when_a_catalogue_module_is_missing(
    entry: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        mod,
        "catalog_entries",
        lambda: (module_entry("geo.countries"), module_entry("geo.regions")),
    )
    _write_manifest(entry)
    assert _exit_code() == 1
    assert "geo.regions" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (
            lambda names: names["CZE"].remove("Ministry of Industry and Trade"),
            "neither",
        ),
        (lambda names: names["USA"].remove("Green Party"), "the party 'Green Party'"),
        (lambda names: names["CZE"].append("Ministry of Magic"), "no name"),
        (lambda names: names["GBR"].append("Department for Work and Pensions"), "both"),
    ],
)
def test_run_checks_the_names_that_need_their_country(
    change: Callable[[dict[str, list[str]]], None],
    problem: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    modules = json.loads(mod.MANIFEST_PATH.read_text(encoding="utf-8"))["modules"]
    bundled = [one for one in modules if one["distribution"] == "bundled"]
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"modules": bundled}), encoding="utf-8")
    monkeypatch.setattr(mod, "MANIFEST_PATH", manifest)
    monkeypatch.setattr(mod, "catalog_entries", tuple)
    run(settings=VerifySettings(strict=False))

    names = json.loads(mod.NATIONAL_NAMES_PATH.read_text(encoding="utf-8"))
    change(names["needs_country"])
    edited = tmp_path / "national_names.json"
    edited.write_text(json.dumps(names), encoding="utf-8")
    monkeypatch.setattr(mod, "NATIONAL_NAMES_PATH", edited)
    assert _exit_code() == 1
    [line] = capsys.readouterr().err.splitlines()
    assert problem in line
