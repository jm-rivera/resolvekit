"""Content keys and atomic result publication for BYOD builds."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from resolvekit.core.config import get_cache_dir
from resolvekit.core.datapack import NORMALIZER_VERSION, DataPackMetadata, PackContent
from resolvekit.core.sqlite_snapshot import SQLiteSnapshot

if TYPE_CHECKING:
    from resolvekit.core.byod.intake import RecordSchema

# Bump when the build logic or cache layout changes in a way that
# invalidates all existing cached BYOD packs.
BYOD_CACHE_VERSION = "7"

_TALLY_FILE = "byod_tally.json"
_MANIFEST_FILE = "byod_cache.json"


@dataclass(frozen=True)
class BuildTally:
    linked: int
    minted: int
    skipped: int
    ambiguous: int
    errors: list[str]


def _typed_value(value: Any) -> Any:
    if isinstance(value, dict):
        return [
            "mapping",
            [
                [_typed_value(key), _typed_value(value[key])]
                for key in sorted(value, key=str)
            ],
        ]
    if isinstance(value, (tuple, list)):
        return ["sequence", [_typed_value(item) for item in value]]
    if value is None or isinstance(value, (str, int, float, bool)):
        return ["scalar", value]
    cls = type(value)
    return ["object", f"{cls.__module__}.{cls.__qualname__}", str(value)]


def byod_build_identity(
    *,
    records: list[dict[str, Any]],
    schema: RecordSchema,
    domain: str,
    namespace: str,
    pack_type: str,
    options: dict[str, Any],
    base_identity: list[PackContent] | None = None,
) -> str:
    """Identify ordered logical build inputs independently of the cache format."""
    digest = hashlib.sha256()
    for row in records:
        try:
            serialized = json.dumps(row, sort_keys=True)
        except TypeError:
            # Dataframe rows can contain dates and other non-JSON values. Keep
            # these distinct from text without changing their intake behavior.
            serialized = json.dumps(_typed_value(row))
            digest.update(b"typed:")
        digest.update(serialized.encode())
        digest.update(b"\n")
    metadata = {
        "schema": asdict(schema),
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
    return hashlib.sha256(f"{BYOD_CACHE_VERSION}:{identity}".encode()).hexdigest()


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
            records=records,
            schema=schema,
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
    if not cache:
        return Path(tempfile.mkdtemp(prefix="resolvekit-byod-")), None

    parent = byod_cache_dir()
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=parent, prefix=f"{key}.tmp.")), cached_pack_dir(
        key
    )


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
            any(type(value) is not int or value < 0 for value in counts)
            or sum(counts) != row_count
            or not isinstance(tally.errors, list)
            or any(not isinstance(error, str) for error in tally.errors)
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
