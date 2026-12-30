"""Verify bundled data integrity against the module manifest.

Checks that src/resolvekit/_data/manifest.json lists every catalogue module, except
those in ``UNBUILT_MODULE_IDS``, and that every bundled module has:
- Its SQLite file present at the expected path.
- A SHA-256 checksum matching checksums["sqlite"] in the manifest.
- Artifact files, such as a calibrator, that match the checksums in metadata.json.
- Attribute JSON that is strict, so without NaN or Infinity.
- Rows that the entity model can read, as a query does.

Remote modules are checked for the presence of metadata.json and a populated
``remote_artifacts['sqlite']`` spec. No local SQLite or symspell is expected,
as those ship from the GitHub Release and are fetched on first use.

Recompiles the group snapshots and compares the result with
``_data/groups/groups.json``.

Also checks that curated YAML data files are not stale (i.e. were refreshed
within a policy window), and that no group list is past its ``check_after`` date.
Staleness is a warning by default and a failure under ``strict``. A YAML file that is
missing, unreadable or without its date always fails.

Exit 0 on success. Exit 1 on any failure with a descriptive message.

Usage::

    uv run python -m scripts.release.verify_bundled_data
    RESOLVEKIT_VERIFY_STRICT=1 uv run python -m scripts.release.verify_bundled_data
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml
from pydantic import ValidationError

from resolvekit._core.module_registry import module_id_to_suffix
from resolvekit._core.store import SQLiteEntityStore
from resolvekit.builder.group_snapshots import (
    CATALOGUE_PATH,
    PAGE_PATH,
    catalogue_is_current,
    load_lists,
    overdue_lists,
)
from resolvekit.builder.module_catalog import catalog_entries
from resolvekit.builder.source_files import SourceFileError, validation_problems
from resolvekit.builder.utils import sha256_file
from scripts.release._common import PROJECT_ROOT
from scripts.release.sync_manifest import UNBUILT_MODULE_IDS

MANIFEST_PATH = PROJECT_ROOT / "src" / "resolvekit" / "_data" / "manifest.json"
DATA_ROOT = PROJECT_ROOT / "src" / "resolvekit" / "_data"
BUILDER_DATA = PROJECT_ROOT / "src" / "resolvekit" / "builder" / "data"


@dataclass(frozen=True, slots=True, kw_only=True)
class VerifySettings:
    # Fail, in place of warning, when a source list is out of date.
    strict: bool = False


def _verify_yaml_freshness(
    yaml_path: Path,
    *,
    date_key: str,
    max_age_days: int,
    today: date | None = None,
) -> str | None:
    """Return a message if one curated YAML is out of date, else None.

    Reads ``generated_from[date_key]`` and compares it against ``today``
    (defaults to ``date.today()``).

    Raises:
        ValueError: If the file is missing or unreadable, or has no valid date.
    """
    today = today or date.today()
    if not yaml_path.exists():
        raise ValueError(f"{yaml_path.name}: file not found")

    try:
        data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{yaml_path.name}: failed to parse YAML — {exc}") from exc

    generated_from = (data or {}).get("generated_from", {}) or {}
    raw = generated_from.get(date_key)
    if raw is None:
        raise ValueError(f"{yaml_path.name}: 'generated_from.{date_key}' not found")

    # PyYAML parses a bare date as datetime.date and a quoted date as str.
    if isinstance(raw, date):
        query_date = raw
    else:
        try:
            query_date = date.fromisoformat(str(raw))
        except ValueError as exc:
            raise ValueError(
                f"{yaml_path.name}: '{date_key}' is not a valid ISO date: {raw!r}"
            ) from exc

    age_days = (today - query_date).days
    if age_days > max_age_days:
        return (
            f"{yaml_path.name}: '{date_key}' is {age_days} days old"
            f" (limit {max_age_days}); please refresh the data"
        )
    return None


def _module_dir(module_id: str, domain: str) -> Path:
    suffix = module_id_to_suffix(module_id)
    if suffix is None:
        raise ValueError(f"cannot derive on-disk suffix for {module_id!r}")
    return DATA_ROOT / domain / suffix


def _verify_bundled(module_id: str, entry: dict) -> list[str]:
    """Return a list of error strings (empty = OK) for a bundled module."""
    errors: list[str] = []
    module_dir = _module_dir(module_id, entry.get("domain", ""))
    checksums = entry.get("checksums", {})
    sqlite_checksum = checksums.get("sqlite")

    store_file = entry.get("store_file")
    if store_file:
        sqlite_path = module_dir / store_file
    else:
        sqlite_path = next(module_dir.glob("*.sqlite"), None)
        if sqlite_path is None:
            errors.append(f"[{module_id}] SQLite not found in {module_dir}")
            return errors

    meta_path = module_dir / "metadata.json"
    if not meta_path.exists():
        errors.append(f"[{module_id}] metadata.json not found in {module_dir}")
    else:
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        recorded = metadata.get("checksums") or {}
        for artifact, filename in (metadata.get("artifacts") or {}).items():
            path = module_dir / filename
            if not path.exists():
                errors.append(f"[{module_id}] {artifact} not found: {path}")
            elif artifact not in recorded:
                errors.append(f"[{module_id}] no checksum for {filename}")
            elif sha256_file(path) != recorded[artifact]:
                errors.append(f"[{module_id}] SHA-256 mismatch for {filename}")

    if not sqlite_path.exists():
        errors.append(f"[{module_id}] SQLite not found: {sqlite_path}")
        return errors

    if sqlite_checksum:
        actual = sha256_file(sqlite_path)
        if actual != sqlite_checksum:
            errors.append(
                f"[{module_id}] SHA-256 mismatch for {sqlite_path.name}:\n"
                f"  expected: {sqlite_checksum}\n"
                f"  actual:   {actual}"
            )
    else:
        errors.append(f"[{module_id}] no checksums.sqlite in the manifest")

    uri = sqlite_path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        (invalid,) = db.execute(
            "SELECT count(*) FROM entities "
            "WHERE attrs_json IS NOT NULL AND NOT json_valid(attrs_json)"
        ).fetchone()
    if invalid:
        errors.append(
            f"[{module_id}] {invalid} row(s) with invalid attrs_json in "
            f"{sqlite_path.name}"
        )
        return errors  # The model cannot read such rows either.

    errors.extend(f"[{module_id}] {problem}" for problem in _unreadable(sqlite_path))
    return errors


def _unreadable(database: Path) -> Iterator[str]:
    """Describe each entity of *database* that the entity model refuses."""
    store = SQLiteEntityStore(database, shipped=True)
    with closing(store):
        for entity_id in sorted(store.all_entity_ids()):
            try:
                store.bulk_get_entities([entity_id])
            except ValidationError as error:
                yield from validation_problems(
                    f"{database.name}: {entity_id}", None, error
                )


def _verify_remote(module_id: str, entry: dict) -> list[str]:
    """Return a list of error strings (empty = OK) for a remote module.

    For remote-distribution modules only ``metadata.json`` and a populated
    ``remote_artifacts['sqlite']`` spec are expected locally; the sqlite and
    any other artifacts (symspell, calibrator) are fetched from the GitHub
    Release at runtime.
    """
    errors: list[str] = []
    module_dir = _module_dir(module_id, entry.get("domain", ""))

    meta_path = module_dir / "metadata.json"
    if not meta_path.exists():
        errors.append(f"[{module_id}] metadata.json not found: {meta_path}")
        return errors

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append(f"[{module_id}] metadata.json failed to parse: {exc}")
        return errors

    remote_artifacts = meta.get("remote_artifacts") or {}
    sqlite_spec = (
        remote_artifacts.get("sqlite") if isinstance(remote_artifacts, dict) else None
    )
    if not isinstance(sqlite_spec, dict) or not sqlite_spec.get("url"):
        errors.append(
            f"[{module_id}] metadata.json missing remote_artifacts['sqlite'].url — "
            f"re-run scripts.release.release_data"
        )

    return errors


def _verify_groups() -> list[str]:
    """Return an error when the group file or page differs from the snapshots."""
    try:
        if catalogue_is_current():
            return []
    except SourceFileError as exc:
        return [f"group snapshots: {problem}" for problem in exc.problems]
    return [
        f"{CATALOGUE_PATH.name} or {PAGE_PATH.name} differs from the group snapshots — "
        "run scripts.build.compile_groups"
    ]


def run(*, settings: VerifySettings) -> None:
    """Verify bundled data integrity; sys.exit(1) on any failure."""
    if not MANIFEST_PATH.exists():
        print(f"FAIL: manifest not found at {MANIFEST_PATH}", file=sys.stderr)
        sys.exit(1)

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    modules = manifest.get("modules", [])

    listed = {entry.get("module_id") for entry in modules} | UNBUILT_MODULE_IDS
    all_errors = [
        f"[{entry.module_id}] in the module catalogue but not in the manifest"
        for entry in catalog_entries()
        if entry.module_id not in listed
    ]

    freshness_checks = [
        (BUILDER_DATA / "oecd_dac.yaml", "oecd_query_date", 1095),
    ]
    freshness_messages: list[str] = []
    for yaml_path, date_key, max_age_days in freshness_checks:
        try:
            message = _verify_yaml_freshness(
                yaml_path, date_key=date_key, max_age_days=max_age_days
            )
        except ValueError as exc:
            all_errors.append(str(exc))
        else:
            if message:
                freshness_messages.append(message)
    freshness_messages.extend(
        f"{snapshot.id}: 'check_after' was {snapshot.check_after}; "
        "please refresh the group list"
        for snapshot in overdue_lists(load_lists(), today=date.today())
    )
    if freshness_messages:
        if settings.strict:
            all_errors.extend(freshness_messages)
        else:
            for msg in freshness_messages:
                print(f"WARNING: {msg}")

    for entry in modules:
        module_id = entry.get("module_id", "<unknown>")
        distribution = entry.get("distribution", "")

        if distribution == "bundled":
            all_errors.extend(_verify_bundled(module_id, entry))
        elif distribution == "remote":
            all_errors.extend(_verify_remote(module_id, entry))
        else:
            all_errors.append(f"[{module_id}] unknown distribution '{distribution}'")

    all_errors.extend(_verify_groups())

    if all_errors:
        for err in all_errors:
            print(f"FAIL: {err}", file=sys.stderr)
        sys.exit(1)

    print(f"OK: verified {len(modules)} module(s) from {MANIFEST_PATH}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        raise SystemExit(
            "verify_bundled_data.py takes no CLI arguments. "
            "Set RESOLVEKIT_VERIFY_STRICT=1 for strict mode."
        )
    strict = os.environ.get("RESOLVEKIT_VERIFY_STRICT") == "1"
    run(settings=VerifySettings(strict=strict))
