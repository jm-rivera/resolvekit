"""Content keys and atomic result publication for BYOD builds."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from dataclasses import asdict, dataclass
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from resolvekit._core.byod.intake import normalize_records
from resolvekit._core.config import get_cache_dir
from resolvekit._core.datapack import NORMALIZER_VERSION, DataPackMetadata, PackContent
from resolvekit._core.sqlite_snapshot import SQLiteSnapshot

if TYPE_CHECKING:
    from resolvekit._core.byod.intake import ByodRecord, RecordSchema

# Bump when the build logic or cache layout changes in a way that
# invalidates all existing cached BYOD packs.
BYOD_CACHE_VERSION = "21"

_TALLY_FILE = "byod_tally.json"
_MANIFEST_FILE = "byod_cache.json"


@dataclass(frozen=True)
class BuildTally:
    linked: int
    minted: int
    skipped: int
    ambiguous: int
    errors: list[str]
    unused_dates: int
    left_out: list[str]
    shared_codes: list[str]
    unlike: list[str]


def _identity_fields(record: ByodRecord) -> dict[str, Any]:
    """Return the fields of a record that identify it.

    Generated entity IDs hold the identity, so a record without dates has the one that
    it had before records could have dates.
    """
    fields = vars(record)
    if record.period is not None:
        return fields
    return {name: value for name, value in fields.items() if name != "period"}


def byod_build_identity(
    *,
    records: list[ByodRecord],
    domain: str,
    namespace: str,
    pack_type: str,
    options: dict[str, Any],
    base_identity: list[PackContent] | None = None,
) -> str:
    """Identify ordered logical build inputs independently of the cache format."""
    digest = hashlib.sha256()
    # One encoder call per row dominates large tables. Batches bound the memory.
    for batch in batched(records, 1000):
        rows = [_identity_fields(record) for record in batch]
        digest.update(json.dumps(rows, sort_keys=True, allow_nan=False).encode())
        digest.update(b"\n")
    metadata = {
        "row_format": 1,
        "domain": domain,
        "namespace": namespace,
        "pack_type": pack_type,
        "options": options,
        "normalizer_version": NORMALIZER_VERSION,
        "base_identity": [pack.model_dump(mode="json") for pack in base_identity or ()],
    }
    digest.update(json.dumps(metadata, sort_keys=True).encode())
    return digest.hexdigest()


def cache_key_for_build(identity: str) -> str:
    """Return the cache key of a build."""
    # Each version of SQLite writes other bytes, which a fingerprint covers. The
    # identity leaves the version out, so generated entity IDs do not change with it.
    key = f"{BYOD_CACHE_VERSION}:{sqlite3.sqlite_version}:{identity}"
    return hashlib.sha256(key.encode()).hexdigest()


def byod_cache_key(
    *,
    records: list[dict[str, Any]],
    schema: RecordSchema,
    domain: str,
    namespace: str,
    pack_type: str,
    options: dict[str, Any],
    base_identity: list[PackContent] | None = None,
) -> str:
    return cache_key_for_build(
        byod_build_identity(
            records=normalize_records(records, schema),
            domain=domain,
            namespace=namespace,
            pack_type=pack_type,
            options=options,
            base_identity=base_identity,
        )
    )


def byod_cache_dir() -> Path:
    return get_cache_dir() / "byod"


def cached_pack_dir(key: str) -> Path:
    return byod_cache_dir() / key


def prepare_build_dir(key: str, *, cache: bool) -> tuple[Path, Path | None]:
    """Return an empty folder to build in, and the cache entry that it becomes.

    Raises:
        OSError: If the cache folder cannot be written.
    """
    if not cache:
        return Path(tempfile.mkdtemp(prefix="resolvekit-byod-")), None

    parent = byod_cache_dir()
    # Made with the normal umask, unlike mkdtemp(), because it becomes the entry and
    # other users may share the cache.
    stage = parent / f"{key}.tmp.{uuid4().hex}"
    try:
        parent.mkdir(parents=True, exist_ok=True)
        stage.mkdir()
    except OSError as exc:
        # The number of the error gives the same subclass of OSError.
        raise OSError(
            exc.errno,
            f"{exc.strerror}: resolvekit cannot write its cache of your records. Pass "
            "cache=False to use a temporary folder, or choose a writable one with "
            "RESOLVEKIT_CACHE_DIR or configure(cache_dir=...)",
            str(parent),
        ) from exc
    return stage, cached_pack_dir(key)


def write_cache_manifest(pack_dir: Path, key: str, tally: BuildTally) -> None:
    tally_bytes = json.dumps(asdict(tally), sort_keys=True).encode()
    (pack_dir / _TALLY_FILE).write_bytes(tally_bytes)
    metadata_path = pack_dir / "metadata.json"
    manifest = {
        "key": key,
        "tally": hashlib.sha256(tally_bytes).hexdigest(),
        "metadata": hashlib.sha256(metadata_path.read_bytes()).hexdigest(),
        "sqlite": SQLiteSnapshot.capture(pack_dir / "entities.sqlite").digest,
    }
    (pack_dir / _MANIFEST_FILE).write_text(json.dumps(manifest), encoding="utf-8")


def read_cached_tally(pack_dir: Path, key: str, row_count: int) -> BuildTally | None:
    """Return a complete verified report, or diagnose a corrupt cache entry."""
    if not pack_dir.exists():
        return None

    try:
        tally_bytes = (pack_dir / _TALLY_FILE).read_bytes()
        tally = BuildTally(**json.loads(tally_bytes))
        counts = (tally.linked, tally.minted, tally.skipped, tally.ambiguous)
        if (
            any(
                type(value) is not int or value < 0
                for value in (*counts, tally.unused_dates)
            )
            or sum(counts) != row_count
            or any(
                not isinstance(messages, list)
                or any(not isinstance(message, str) for message in messages)
                for messages in (
                    tally.errors,
                    tally.left_out,
                    tally.shared_codes,
                    tally.unlike,
                )
            )
        ):
            raise ValueError("Invalid BYOD tally")

        metadata_bytes = (pack_dir / "metadata.json").read_bytes()
        metadata = DataPackMetadata.model_validate_json(metadata_bytes)
        if (
            metadata.normalizer_version != NORMALIZER_VERSION
            or metadata.store_type != "sqlite"
            or metadata.store_file != "entities.sqlite"
        ):
            raise ValueError("Invalid BYOD cache metadata")
        snapshot = SQLiteSnapshot.capture(pack_dir / metadata.store_file)
        manifest = json.loads((pack_dir / _MANIFEST_FILE).read_text(encoding="utf-8"))
        if manifest != {
            "key": key,
            "tally": hashlib.sha256(tally_bytes).hexdigest(),
            "metadata": hashlib.sha256(metadata_bytes).hexdigest(),
            "sqlite": snapshot.digest,
        }:
            raise ValueError("BYOD cache manifest does not match the artifacts")
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid BYOD cache entry at {pack_dir}: {exc}") from exc
    return tally


def commit_build(build_dir: Path, final_dir: Path) -> None:
    """Atomically publish a complete entry or leave an existing winner in place."""
    try:
        os.replace(build_dir, final_dir)
    except OSError:
        if not final_dir.is_dir():
            raise
