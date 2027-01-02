"""Verify bundled data integrity against the module manifest.

Checks that src/resolvekit/_data/manifest.json lists every catalogue module, except
those in ``UNBUILT_MODULE_IDS``, and that every bundled module has:
- Its SQLite file present at the expected path.
- A SHA-256 checksum matching checksums["sqlite"] in the manifest.
- Artifact files, such as a calibrator, that match the checksums in metadata.json.
- Attribute JSON that is strict, so without NaN or Infinity.
- Rows that the entity model can read, as a query does.

Remote modules are checked for the presence of metadata.json and a populated
``remote_artifacts['sqlite']`` spec. No local database or index is expected,
as those ship from the GitHub Release and are fetched on first use.

Checks that ``national_names.json`` says of each name of a ministry, office or party if
it needs its country, and that it has no other names.

Checks that no two records of the bundled modules have one name or code, unless
``shared_names.yaml`` lists it.

Builds the indexes of names in ``_data/names`` again and compares them.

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
import re
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml
from pydantic import ValidationError

from resolvekit._core.api.loading.module_catalog import ON_REQUEST_MODULE_IDS
from resolvekit._core.module_registry import module_id_to_suffix
from resolvekit._core.store import SQLiteEntityStore
from resolvekit._core.util.iso_codes import iso2_to_iso3
from resolvekit._core.util.normalization import text_key
from resolvekit._packs.org._donor import agency_donor
from resolvekit.builder.group_snapshots import (
    CATALOGUE_PATH,
    PAGE_PATH,
    catalogue_is_current,
    load_lists,
    overdue_lists,
)
from resolvekit.builder.module_catalog import catalog_entries
from resolvekit.builder.name_files import write_shipped_indexes
from resolvekit.builder.shared_names import shared_in_packs_problems
from resolvekit.builder.source_files import SourceFileError, validation_problems
from resolvekit.builder.utils import sha256_file
from scripts.release._common import PROJECT_ROOT
from scripts.release.sync_manifest import UNBUILT_MODULE_IDS

MANIFEST_PATH = PROJECT_ROOT / "src" / "resolvekit" / "_data" / "manifest.json"
DATA_ROOT = PROJECT_ROOT / "src" / "resolvekit" / "_data"
BUILDER_DATA = PROJECT_ROOT / "src" / "resolvekit" / "builder" / "data"
NATIONAL_NAMES_PATH = (
    PROJECT_ROOT / "src/resolvekit/_core/matching/data/national_names.json"
)

# How the names of ministries and offices begin, as ``text_key`` writes them.
_NATIONAL_BODY = re.compile(
    r"(the )?(ministry|ministere|ministerio|department|departamento|office|secretariat"
    r"|secretaria|government|gouvernement|agency for|national|federal|state"
    r"|prime minister|central)\b"
)
# The first letters of a country's name, which its adjective shares: "Aust", "Austrian".
_STEM_LETTERS = 4
# Letters that begin a word in the names of more countries name none of them: "federal".
_MOST_COUNTRIES = 5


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
    any other artifacts (names, calibrator) are fetched from the GitHub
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


def _verify_name_indexes() -> list[str]:
    """Return an error for each index of names that the packs no longer give."""
    return [
        f"names/{path.name} is out of date — run scripts.build.build_name_indexes"
        for path in write_shipped_indexes(DATA_ROOT, check=True)
    ]


def _verify_shared_names(modules: list[dict]) -> list[str]:
    """Return an error for each name or code that two records share by mistake."""
    try:
        return shared_in_packs_problems(
            [
                next(_module_dir(one["module_id"], one["domain"]).glob("*.sqlite"))
                for one in modules
                if one["distribution"] == "bundled"
                and one["module_id"] not in ON_REQUEST_MODULE_IDS
            ]
        )
    except SourceFileError as exc:
        return [*exc.problems]


def _verify_national_names(
    governments: Path, parties: Path, countries: Path
) -> list[str]:
    """Return an error for each name that the list of national names lacks or misplaces.

    A name that begins as those of ministries do, without a word of its country, must
    be in the list: "Ministry of Commerce" is a name in many countries. So must every
    name of a political party. Every listed name must be one that an agency or party of
    its country still has, or the rest of one that begins with its country: resolvekit
    reads "Czech National Bank" as "National Bank" too.
    """
    owners: dict[str, set[str]] = {}
    with closing(sqlite3.connect(countries)) as db:
        for entity_id, name in db.execute("SELECT entity_id, value FROM names"):
            for word in text_key(name).split():
                if len(word) >= _STEM_LETTERS:
                    country = entity_id.removeprefix("country/")
                    owners.setdefault(word[:_STEM_LETTERS], set()).add(country)
    named = {
        stem: countries_of
        for stem, countries_of in owners.items()
        if len(countries_of) <= _MOST_COUNTRIES
    }
    stored: dict[tuple[str, str], str] = {}
    with closing(sqlite3.connect(governments)) as db:
        for entity_id, name in db.execute("SELECT entity_id, value FROM names"):
            donor = agency_donor(entity_id)
            if donor is not None and donor.isalpha():
                stored[donor, text_key(name)] = name
    after_country = {
        (donor, rest)
        for donor, key in stored
        for first, _, rest in [key.partition(" ")]
        if donor in named.get(first[:_STEM_LETTERS], ())
    }
    party_names: dict[tuple[str, str], str] = {}
    with closing(sqlite3.connect(parties)) as db:
        for country, name in db.execute(
            "SELECT json_extract(attrs_json, '$.country_code'), value "
            "FROM names JOIN entities USING (entity_id)"
        ):
            party_names[iso2_to_iso3(country or "") or "no country", text_key(name)] = (
                name
            )
    data = json.loads(NATIONAL_NAMES_PATH.read_text(encoding="utf-8"))
    lists = [
        {
            (donor, text_key(name))
            for donor, names in data[key].items()
            for name in names
        }
        for key in ("needs_country", "identifies")
    ]
    listed = lists[0] | lists[1]
    where = NATIONAL_NAMES_PATH.name
    return [
        *(
            f"{where}: '{name}' ({key[0]}) is in neither list"
            for key, name in sorted(stored.items())
            if key not in listed
            and _NATIONAL_BODY.match(key[1])
            and not any(
                key[0] in named.get(word[:_STEM_LETTERS], ()) for word in key[1].split()
            )
        ),
        *(
            f"{where}: the party '{name}' ({key[0]}) is in neither list"
            for key, name in sorted(party_names.items())
            if key not in listed
        ),
        *(
            f"{where}: '{key}' ({donor}) is no name of an agency or party of the country"
            for donor, key in sorted(
                listed - stored.keys() - party_names.keys() - after_country
            )
        ),
        *(
            f"{where}: '{key}' ({donor}) is in both lists"
            for donor, key in sorted(lists[0] & lists[1])
        ),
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
    if not all_errors:  # It needs packs that are there and can be read.
        all_errors.extend(_verify_shared_names(modules))
        all_errors.extend(_verify_name_indexes())
    if {"org.governments", "geo.countries"} <= {m.get("module_id") for m in modules}:
        all_errors.extend(
            _verify_national_names(
                DATA_ROOT / "org" / "governments" / "entities.sqlite",
                DATA_ROOT / "org" / "political_parties" / "entities.sqlite",
                DATA_ROOT / "geo" / "countries" / "entities.sqlite",
            )
        )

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
