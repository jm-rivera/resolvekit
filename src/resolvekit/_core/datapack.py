"""DataPack loading and management."""

import errno
import hashlib
import importlib.metadata
import io
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cache, cached_property
from pathlib import Path
from typing import Any, Literal

from packaging.version import InvalidVersion, Version
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictBool,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from resolvekit._core import sqlite_snapshot
from resolvekit._core.errors import (
    DataPackNormalizerVersionError,
    DataPackRuntimeVersionError,
    IncompatibleVersionError,
)
from resolvekit._core.sqlite_snapshot import (
    FileGeneration,
    FileState,
    SQLiteSnapshot,
    file_generation,
)
from resolvekit._core.version import check_version_compatibility

# Entity schema version written into every built datapack. A change requires a
# full rebuild and release. Raise the major version when an earlier resolvekit
# would misread the new packs, because it then refuses them.
ENTITY_SCHEMA_VERSION: str = "1.0"

# Bump (e.g. "casefold.2") whenever normalize_code's output changes for ANY system, so the
# load gate forces a rebuild of packs written under the old convention.
NORMALIZER_VERSION: str = "casefold.1"


def _is_version_below(actual: str, required: str) -> bool:
    """Return True if *actual* is a strictly lower PEP 440 version than *required*.

    PEP 440 order gives ``1.0b1 < 1.0b2 < 1.0rc1 < 1.0``. If either string is
    malformed, compares them as text, so that bad metadata can still trigger the
    runtime version gate.
    """
    try:
        return Version(actual) < Version(required)
    except InvalidVersion:
        return actual < required


@cache
def _installed_version() -> str:
    try:
        return importlib.metadata.version("resolvekit")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0"


def _check_versions(
    *,
    module_id: str,
    entity_schema_version: str,
    min_resolvekit_version: str | None,
) -> None:
    """Refuse a pack that this resolvekit cannot read.

    Raises:
        DataPackRuntimeVersionError: The pack requires a later resolvekit.
        IncompatibleVersionError: The entity schema version has another major
            number or another form.
    """
    installed = _installed_version()
    if min_resolvekit_version is not None and _is_version_below(
        installed, min_resolvekit_version
    ):
        raise DataPackRuntimeVersionError(
            required_version=min_resolvekit_version,
            installed_version=installed,
            module_id=module_id,
        )
    try:
        readable = check_version_compatibility(
            ENTITY_SCHEMA_VERSION, entity_schema_version
        ).compatible
    except ValueError:
        # A version in another form comes from an unknown builder.
        readable = False
    if not readable:
        raise IncompatibleVersionError(
            module_id=module_id,
            field="entity_schema_version",
            found=entity_schema_version,
            supported=ENTITY_SCHEMA_VERSION,
        )


class PackContent(BaseModel):
    """Stable identity of a verified catalogue artifact."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    module_id: str
    datapack_id: str
    content_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class ByodOverlayMetadata(BaseModel):
    """Verified inputs and the IDs created by a BYOD overlay."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(strict=True, ge=1, le=1)
    base: tuple[PackContent, ...] = Field(min_length=1)
    parents: tuple[PackContent, ...]
    created_ids: tuple[str, ...]

    @field_validator("created_ids")
    @classmethod
    def validate_created_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not entity_id for entity_id in value) or len(set(value)) != len(value):
            raise ValueError("created_ids must be nonempty and unique entity IDs")
        return value


class RemoteArtifactSpec(BaseModel):
    """Download spec for one artifact in a remote-distribution datapack.

    A remote module declares one for the sqlite database and one for each entry
    in ``artifacts``. Assets are gzip-compressed on the GitHub Release.
    ``gz_sha256`` verifies the downloaded bytes, and ``sha256`` and ``size_mb``
    describe the decompressed file.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(..., description="GitHub Release asset URL for the .gz file")
    sha256: str = Field(
        ..., description="SHA-256 of the decompressed file as it lives on disk"
    )
    gz_sha256: str = Field(..., description="SHA-256 of the .gz asset on the wire")
    size_mb: float | None = Field(
        default=None,
        description="Decompressed on-disk size in MB (informational)",
    )


class DataPackMetadata(BaseModel):
    """Metadata for a versioned DataPack.

    A DataPack is a versioned set of artifacts: a SQLite database of entities, a
    full-text index and source attribution. Overlay packs add to base packs.

    ``remote_url`` and ``download_size_mb`` are properties derived from
    ``remote_artifacts``, so ``model_dump()`` leaves them out.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    datapack_id: str = Field(..., description="Unique datapack identifier")
    module_id: str = Field(..., description="Stable module identifier")
    domain_pack_id: str = Field(..., description="Domain pack identifier (geo, org)")
    module_dependencies: list[str] = Field(
        default_factory=list,
        description="Module IDs that must be present in the same composition",
    )
    entity_schema_version: str = Field(..., description="Entity schema version")
    feature_schema_version: str = Field(..., description="Feature schema version")
    # Keep this position: model_dump() order must match the key order of the
    # bundled metadata.json files.
    normalizer_version: str = Field(
        default="legacy",
        description=(
            "Code-normalizer version used when this pack was built. "
            "Absent/legacy packs pre-date the contract; the load gate rejects them."
        ),
    )
    index_versions: dict[str, Any] = Field(
        default_factory=dict, description="Index versions"
    )
    build_timestamp: str = Field(..., description="ISO timestamp of creation")
    source_datasets: list[str] = Field(
        default_factory=list, description="Source datasets used"
    )
    artifacts: dict[str, str] | None = Field(
        default=None, description="Optional artifact filenames"
    )
    description: str | None = Field(default=None)
    checksums: dict[str, str] | None = Field(
        default=None, description="SHA256 checksums"
    )

    # Distribution fields
    distribution: Literal["bundled", "remote"] = Field(
        default="bundled",
        description="Distribution strategy: 'bundled' (in wheel) or 'remote' (lazy download)",
    )
    remote_artifacts: dict[str, "RemoteArtifactSpec"] | None = Field(
        default=None,
        description=(
            "Per-artifact GitHub Release download specs (URL + checksums + size). "
            "Required for 'remote' distribution; must include the 'sqlite' key for "
            "the main database. Each key in 'artifacts' must also have a matching "
            "entry here. None for 'bundled' distribution."
        ),
    )

    # Data versioning fields
    data_version: str | None = Field(
        default=None,
        description="CalVer (e.g. '2026.04') for pack data version, independent of resolvekit code version.",
    )
    min_resolvekit_version: str | None = Field(
        default=None,
        description="Minimum resolvekit runtime version required to load this pack; raises DataPackRuntimeVersionError on load if older.",
    )

    # Overlay-related fields
    pack_type: Literal["base", "overlay", "byod_overlay"] = Field(
        default="base", description="Base, generic overlay, or verified BYOD overlay"
    )
    store_type: str = Field(default="sqlite", description="Store implementation type")
    store_file: str = Field(
        default="entities.sqlite", description="Main data file name"
    )
    link_keys: list[str] | None = Field(
        default=None,
        description="Ordered keys for linking overlay rows (overlay only)",
    )
    base_module_ids: list[str] | None = Field(
        default=None,
        description="Module IDs required as overlay composition ancestry",
    )
    allow_new_entities: bool = Field(
        default=False,
        description="Whether overlay can create new entities (overlay only)",
    )
    byod: ByodOverlayMetadata | None = None
    byod_missing_declared_id: StrictBool = Field(
        default=False,
        description="A standalone BYOD build generated an ID despite a missing declared ID value.",
    )
    declared_outputs: tuple[str, ...] = Field(
        default=(),
        description=(
            "Codes and attributes that the user's records declared, including those "
            "without any value."
        ),
    )
    shipped: StrictBool = Field(
        default=False,
        description=(
            "Set in the copies of resolvekit's own modules in snapshots and bundles, "
            "because a later version pins other data."
        ),
    )
    quality_metrics: dict[str, float | int] | None = Field(
        default=None,
        description=(
            "QA metrics captured at build time (entity_count, names_coverage, "
            "etc.); informational, read by the release ledger. Optional for "
            "back-compat with packs built before this field existed."
        ),
    )

    @field_validator("module_dependencies")
    @classmethod
    def normalize_module_dependencies(cls, value: list[str]) -> list[str]:
        return _normalize_string_list(value)

    @field_validator("base_module_ids")
    @classmethod
    def normalize_base_module_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized = _normalize_string_list(value)
        return normalized or None

    @model_validator(mode="after")
    def validate_module_fields(self) -> "DataPackMetadata":
        if self.is_overlay:
            if not self.base_module_ids:
                raise ValueError("overlay datapacks require base_module_ids")
            if not self.link_keys:
                raise ValueError("overlay datapacks require link_keys")
        elif self.base_module_ids is not None:
            raise ValueError("base datapacks must not declare base_module_ids")

        if self.pack_type == "byod_overlay":
            if self.byod is None:
                raise ValueError("byod_overlay datapacks require BYOD metadata")
            if self.base_module_ids != [pack.module_id for pack in self.byod.base]:
                raise ValueError("base_module_ids must match the ordered BYOD base")
            if self.store_type != "sqlite" or not self.allow_new_entities:
                raise ValueError(
                    "byod_overlay datapacks require SQLite and allow_new_entities"
                )
        elif self.byod is not None:
            raise ValueError("BYOD metadata requires pack_type='byod_overlay'")

        if self.byod_missing_declared_id and self.pack_type != "base":
            raise ValueError("Missing declared ID metadata requires a base datapack")

        if self.distribution == "remote":
            if not self.remote_artifacts or "sqlite" not in self.remote_artifacts:
                raise ValueError("remote datapacks require remote_artifacts['sqlite']")
            artifact_keys = set(self.artifacts or {})
            spec_keys = set(self.remote_artifacts) - {"sqlite"}
            missing = artifact_keys - spec_keys
            if missing:
                raise ValueError(
                    f"remote_artifacts missing specs for declared artifacts: "
                    f"{sorted(missing)}"
                )
            stray = spec_keys - artifact_keys
            if stray:
                raise ValueError(
                    f"remote_artifacts has specs for undeclared artifacts: "
                    f"{sorted(stray)}"
                )
        elif self.remote_artifacts is not None:
            raise ValueError("bundled datapacks must not declare remote_artifacts")
        return self

    @property
    def is_overlay(self) -> bool:
        """Return True if this is an overlay pack."""
        return self.pack_type in ("overlay", "byod_overlay")

    @model_serializer(mode="wrap")
    def serialize_metadata(
        self, serialize: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        data = serialize(self)
        if self.byod is None:
            # Leave the key out, so that older runtimes can read the file and its
            # content identity stays the same.
            data.pop("byod", None)
        if not self.byod_missing_declared_id:
            data.pop("byod_missing_declared_id", None)
        if not self.declared_outputs:
            data.pop("declared_outputs", None)
        if not self.shipped:
            data.pop("shipped", None)
        return data

    @property
    def remote_url(self) -> str | None:
        """URL of the sqlite asset on the GitHub Release, or None for bundled packs."""
        if not self.remote_artifacts:
            return None
        sqlite_spec = self.remote_artifacts.get("sqlite")
        return sqlite_spec.url if sqlite_spec else None

    @property
    def download_size_mb(self) -> float | None:
        """Total size in MB of the remote artifacts after decompression.

        This is the space the cache will take, which is more than the download.
        None when the pack is bundled or records no sizes.
        """
        if not self.remote_artifacts:
            return None
        sizes = [
            spec.size_mb
            for spec in self.remote_artifacts.values()
            if spec.size_mb is not None
        ]
        return sum(sizes) if sizes else None

    @classmethod
    def from_file(cls, path: Path) -> "DataPackMetadata":
        """Load metadata from JSON file.

        Raises:
            DataPackRuntimeVersionError: The fields are invalid, and the pack
                requires a later resolvekit.
            IncompatibleVersionError: The fields are invalid, and the entity
                schema has another major version.
            ValidationError: The fields are invalid for this version.
        """
        data = json.loads(path.read_text(encoding="utf-8"))
        try:
            return cls(**data)
        except ValidationError:
            # A later version can have added or changed fields.
            minimum = data.get("min_resolvekit_version")
            _check_versions(
                module_id=str(data.get("module_id")),
                entity_schema_version=str(
                    data.get("entity_schema_version", ENTITY_SCHEMA_VERSION)
                ),
                min_resolvekit_version=None if minimum is None else str(minimum),
            )
            raise

    def check_readable(self) -> None:
        """Refuse a pack that this resolvekit cannot read.

        Raises:
            DataPackRuntimeVersionError: The pack requires a later resolvekit.
            IncompatibleVersionError: The entity schema is not supported.
        """
        _check_versions(
            module_id=self.module_id,
            entity_schema_version=self.entity_schema_version,
            min_resolvekit_version=self.min_resolvekit_version,
        )

    def to_file(self, path: Path) -> None:
        """Write metadata to JSON file in canonical format."""
        path.write_text(
            json.dumps(self.model_dump(), indent=2, ensure_ascii=True, sort_keys=False)
            + "\n",
            encoding="utf-8",
        )


# Windows reports a symlink loop as ERROR_CANT_RESOLVE_FILENAME.
_WINERROR_CANT_RESOLVE_FILENAME = 1921


def _is_missing(exc: OSError) -> bool:
    """Report a missing file, a broken path or a symlink loop, on any platform."""
    return (
        exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP)
        or getattr(exc, "winerror", None) == _WINERROR_CANT_RESOLVE_FILENAME
    )


def _artifact_generation(path: Path) -> FileGeneration:
    """Identify an auxiliary file by stat, as remote sidecars do."""
    info = path.stat()
    if not sqlite_snapshot._RELIABLE_CTIME and not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular datapack artifact: {path}")
    return file_generation(info)


@dataclass
class ArtifactFile:
    """An auxiliary input observed before a pack can consume it."""

    path: Path
    generation: FileGeneration
    _content: bytes | None = field(init=False, default=None, repr=False, compare=False)
    _unverifiable: bool = field(init=False, default=False, repr=False, compare=False)
    # The ctime and digest of the last read.
    _hashed: tuple[int, str] | None = field(
        init=False, default=None, repr=False, compare=False
    )

    def mark_unverifiable(self) -> None:
        """Remember an earlier failed use, even if the path is later restored."""
        self._unverifiable = True

    @classmethod
    def observe(cls, path: Path) -> "ArtifactFile":
        path = path.absolute()
        return cls(path, _artifact_generation(path))

    def hold(self) -> None:
        """Keep the bytes, so that a later change to the file does not reach a reader.

        Raises:
            ValueError: The file changed since it was observed.
        """
        content = self.path.read_bytes()
        self.record_digest(hashlib.sha256(content).hexdigest())
        self._content = content

    def open_text(self) -> io.TextIOBase:
        """Open the held bytes, or the file, as UTF-8 text."""
        if self._content is not None:
            return io.TextIOWrapper(io.BytesIO(self._content), encoding="utf-8")
        return self.path.open(encoding="utf-8")

    def assert_readable_unchanged(self) -> None:
        """Check what ``open_text`` reads. Held bytes cannot change."""
        if self._content is None:
            self.assert_unchanged()

    def assert_attested(self) -> None:
        """Verify the generation and any earlier attempts to consume it."""
        if self._unverifiable:
            raise ValueError(
                f"Datapack artifact use could not be verified: {self.path}"
            )
        self.assert_unchanged()

    def assert_unchanged(self) -> None:
        try:
            current = _artifact_generation(self.path)
        except OSError as exc:
            if not _is_missing(exc):
                raise
            raise ValueError(f"Datapack artifact changed: {self.path}") from exc
        if current != self.generation or not self._has_known_content():
            raise ValueError(f"Datapack artifact changed: {self.path}")

    def _has_known_content(self) -> bool:
        """Read a hashed file again if its ctime moved, as in ``SQLiteSnapshot``."""
        if self._hashed is None:
            return True
        hashed_ctime, digest = self._hashed
        ctime = self.path.stat().st_ctime_ns
        if ctime != hashed_ctime:
            with self.path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    return False
            self._hashed = (ctime, digest)
        return True

    def record_digest(self, digest: str) -> None:
        """Keep a digest the loader has already verified for this generation."""
        self.assert_unchanged()
        self.digest = digest
        self._hashed = (self.path.stat().st_ctime_ns, digest)

    @cached_property
    def digest(self) -> str:
        """Hash the file, refusing a file that changed since it was observed."""
        self.assert_unchanged()
        ctime = self.path.stat().st_ctime_ns
        with self.path.open("rb") as stream:
            # Windows path stat and descriptor fstat need not describe a file
            # identically. Compare descriptor with descriptor, path with path.
            opened = file_generation(os.fstat(stream.fileno()))
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if file_generation(os.fstat(stream.fileno())) != opened:
                raise ValueError(f"Datapack artifact changed: {self.path}")
        self.assert_unchanged()
        self._hashed = (ctime, digest)
        return digest


class LoadedDataPack:
    """A loaded DataPack: its metadata, database path and artifact paths."""

    def __init__(
        self,
        metadata: DataPackMetadata,
        base_path: Path,
        *,
        metadata_path: Path | None = None,
        metadata_generation: FileGeneration | None = None,
        artifact_generations: tuple[tuple[Path, FileGeneration], ...] = (),
    ):
        self._metadata = metadata
        self._base_path = base_path
        self._metadata_path = metadata_path
        self._metadata_generation = metadata_generation
        self._artifact_generations = artifact_generations
        self._artifact_files = {
            path: ArtifactFile(path, generation)
            for path, generation in artifact_generations
        }
        self._metadata_at_load = metadata.model_dump_json()

    @cached_property
    def sqlite_snapshot(self) -> SQLiteSnapshot:
        spec = (self._metadata.remote_artifacts or {}).get("sqlite")
        if self._metadata.distribution != "remote" or spec is None:
            return SQLiteSnapshot.capture(self.db_path)

        from resolvekit._core.remote import _file_digest

        # Share the digest ``is_cached`` and the checksum validator use, so a
        # verified sidecar or in-process record covers the snapshot too.
        def remote_digest(path: Path, state: FileState) -> str:
            return _file_digest(path, expected=spec.sha256)

        return SQLiteSnapshot.capture(self.db_path, known_digest=remote_digest)

    @cached_property
    def content(self) -> PackContent:
        self.assert_unchanged()
        metadata = self.metadata.model_dump(
            mode="json",
            # A field added later must not change the digest of existing packs,
            # which BYOD overlays record.
            exclude_defaults=True,
            exclude={
                "build_timestamp",
                "description",
                "quality_metrics",
                "checksums",
                "remote_artifacts",
                "distribution",
                "artifacts",
                "store_file",
                "source_datasets",
                "shipped",
            },
        )
        payload = json.dumps(
            {"metadata": metadata, "sqlite": self.sqlite_snapshot.digest},
            sort_keys=True,
        )
        return PackContent(
            module_id=self.module_id,
            datapack_id=self.metadata.datapack_id,
            content_digest=hashlib.sha256(payload.encode()).hexdigest(),
        )

    @cached_property
    def is_shipped(self) -> bool:
        """Whether this is one of resolvekit's own modules, at any path.

        The database has the digest that the manifest pins for the module ID, or
        the pack is a copy that a snapshot or bundle made of such a module. All
        other packs hold user data.
        """
        # Imported here because module_registry imports this module.
        from resolvekit._core.module_registry import get_pinned_digests

        return (
            self.metadata.shipped
            or get_pinned_digests().get(self.module_id) == self.sqlite_snapshot.digest
        )

    def assert_unchanged(self) -> None:
        self.sqlite_snapshot.assert_unchanged()
        if self._metadata_path is not None and self._metadata_generation is not None:
            try:
                ArtifactFile(
                    self._metadata_path, self._metadata_generation
                ).assert_unchanged()
            except ValueError as exc:
                raise ValueError(
                    f"Datapack metadata changed: {self.load_path}"
                ) from exc
        if self.metadata.model_dump_json() != self._metadata_at_load:
            raise ValueError(f"Datapack metadata changed: {self.load_path}")

    def assert_artifacts_unchanged(self) -> None:
        """Check declared auxiliary files before using this pack in a reopen."""
        for artifact in self._artifact_files.values():
            artifact.assert_unchanged()

    def verified_artifact(self, role: str) -> ArtifactFile:
        """Return the generation observed for a declared auxiliary input."""
        path = self.artifact_path(role)
        artifact = (
            self._artifact_files.get(path.absolute()) if path is not None else None
        )
        if artifact is None:
            raise ValueError(f"Datapack input {self.module_id}:{role} was not observed")
        return artifact

    @property
    def metadata(self) -> DataPackMetadata:
        return self._metadata

    @property
    def base_path(self) -> Path:
        """Path to the datapack directory."""
        return self._base_path

    @property
    def load_path(self) -> Path:
        """Directory from which the loader read metadata."""
        if self._metadata_path is not None:
            return self._metadata_path.parent
        return self._base_path

    def matches_generation(self, other: "LoadedDataPack") -> bool:
        """Check that two loads selected the same file generations."""
        return (
            self.load_path == other.load_path
            and self._metadata_generation == other._metadata_generation
            and self.sqlite_snapshot == other.sqlite_snapshot
            and self._artifact_generations == other._artifact_generations
            and self.metadata == other.metadata
        )

    @property
    def pack_id(self) -> str:
        return self._metadata.domain_pack_id

    @property
    def module_id(self) -> str:
        return self._metadata.module_id

    @property
    def version(self) -> str:
        return self._metadata.datapack_id

    @property
    def db_path(self) -> Path:
        """Path to SQLite database."""
        if self._metadata.artifacts and "sqlite" in self._metadata.artifacts:
            return self._base_path / self._metadata.artifacts["sqlite"]
        return self._base_path / self._metadata.store_file

    def artifact_path(self, artifact_type: str) -> Path | None:
        """Get path to a specific artifact."""
        if self._metadata.artifacts:
            filename = self._metadata.artifacts.get(artifact_type)
            if filename:
                return self._base_path / filename
        return None


class DataPackLoader:
    """Loads DataPacks from filesystem.

    DataPack directory structure:
        datapack/
        ├── metadata.json      # Metadata
        ├── entities.sqlite    # SQLite with entity data
        ├── entities_fts.db    # FTS5 index (optional)
        └── symspell.txt       # SymSpell dictionary (optional)
    """

    def __init__(self, validate_checksums: bool = True):
        self._validate_checksums = validate_checksums

    def load(self, path: Path | str) -> LoadedDataPack:
        """Load a DataPack from a directory.

        The files of a remote pack may be in the cache directory.

        Args:
            path: Path to datapack directory

        Returns:
            LoadedDataPack instance

        Raises:
            FileNotFoundError: If directory or required files missing
            ValueError: If metadata invalid
            DataPackRuntimeVersionError: If the pack requires a later resolvekit
            IncompatibleVersionError: If the entity schema is not supported
            DataPackNotAvailableError: If remote pack not cached and
                auto-download disabled
        """
        path = Path(path)

        if not path.is_dir():
            raise FileNotFoundError(f"DataPack directory not found: {path}")

        meta_path = path.absolute() / "metadata.json"
        if not meta_path.exists():
            raise FileNotFoundError(f"Metadata not found: {meta_path}")

        # The manifest overrides distribution fields for a pack at its canonical
        # path, because metadata.json may be older than the manifest.
        metadata_generation = _artifact_generation(meta_path)
        metadata = DataPackMetadata.from_file(meta_path)
        metadata = _overlay_manifest_if_canonical(metadata, path)

        metadata.check_readable()

        # Codes built by another normalizer version would not match.
        if metadata.normalizer_version != NORMALIZER_VERSION:
            raise DataPackNormalizerVersionError(
                expected=NORMALIZER_VERSION,
                found=metadata.normalizer_version,
                module_id=metadata.module_id,
            )

        if metadata.distribution == "remote":
            from resolvekit._core.remote import ensure_datapack_ready

            effective_path = ensure_datapack_ready(metadata, path)
        else:
            effective_path = path

        return self._load_local(
            metadata,
            effective_path,
            metadata_path=meta_path,
            metadata_generation=metadata_generation,
        )

    def _load_local(
        self,
        metadata: DataPackMetadata,
        effective_path: Path,
        *,
        metadata_path: Path | None = None,
        metadata_generation: FileGeneration | None = None,
    ) -> LoadedDataPack:
        """Check resolved metadata against files at this exact directory."""
        if metadata.artifacts and "sqlite" in metadata.artifacts:
            db_path = effective_path / metadata.artifacts["sqlite"]
        else:
            db_path = effective_path / metadata.store_file

        if not db_path.exists():
            raise FileNotFoundError(f"SQLite database not found: {db_path}")

        artifact_generations: list[tuple[Path, FileGeneration]] = []
        for artifact_type, filename in (metadata.artifacts or {}).items():
            if artifact_type == "sqlite":
                continue  # SQLiteSnapshot captures the store independently.
            artifact_path = effective_path / filename
            absolute_path = artifact_path.absolute()
            try:
                generation = _artifact_generation(absolute_path)
            except OSError as exc:
                if not _is_missing(exc):
                    raise
                raise FileNotFoundError(
                    f"Artifact '{artifact_type}' not found: {artifact_path}"
                ) from exc
            artifact_generations.append((absolute_path, generation))

        loaded = LoadedDataPack(
            metadata,
            effective_path,
            metadata_path=metadata_path,
            metadata_generation=metadata_generation,
            artifact_generations=tuple(artifact_generations),
        )
        if (
            retained_composition_cache() == "memory"
            and loaded.artifact_path("symspell") is not None
        ):
            # Read again when the first spelling correction builds its index.
            loaded.verified_artifact("symspell").hold()
        if self._validate_checksums and (
            metadata.checksums or metadata.remote_artifacts
        ):
            self._validate_artifact_checksums(loaded)
        return loaded

    def _validate_artifact_checksums(self, loaded: LoadedDataPack) -> None:
        """Validate artifact checksums against the metadata.

        Remote packs take them from ``remote_artifacts[*].sha256`` and bundled
        packs from ``checksums``.
        """
        metadata = loaded.metadata
        base_path = loaded.base_path
        expected: dict[str, str] = {}
        if metadata.remote_artifacts:
            expected.update(
                {
                    atype: spec.sha256
                    for atype, spec in metadata.remote_artifacts.items()
                }
            )
        if metadata.checksums:
            for atype, csum in metadata.checksums.items():
                expected.setdefault(atype, csum)

        if not expected:
            return

        checksum_targets: dict[str, Path] = {
            "sqlite": base_path / metadata.store_file,
        }
        if metadata.artifacts:
            checksum_targets.update(
                {
                    artifact_type: base_path / filename
                    for artifact_type, filename in metadata.artifacts.items()
                }
            )

        from resolvekit._core.remote import _file_digest

        for artifact_type, expected_hash in expected.items():
            path = checksum_targets.get(artifact_type)
            if path is None:
                continue

            # Check SQLite through the snapshot the catalogue is built from, and
            # reuse verified digests of remote files, so each is read at most once.
            if artifact_type == "sqlite":
                actual_hash = loaded.sqlite_snapshot.digest
            elif metadata.distribution == "remote":
                actual_hash = _file_digest(path, expected=expected_hash)
                loaded.verified_artifact(artifact_type).record_digest(actual_hash)
            else:
                actual_hash = loaded.verified_artifact(artifact_type).digest
            if actual_hash != expected_hash.lower():
                raise ValueError(
                    f"Checksum mismatch for {artifact_type} at {path}: "
                    f"expected {expected_hash}, got {actual_hash}"
                )


def _normalize_string_list(values: list[str]) -> list[str]:
    normalized = [value.strip() for value in values if value.strip()]
    return list(dict.fromkeys(normalized))


_retained_inputs_only: ContextVar[bool] = ContextVar(
    "resolvekit_retained_inputs_only", default=False
)


# Where a retained open keeps the SQLite files that it derives. "memory" means that
# it writes none, and reads its databases from memory where they fit.
type CompositionCache = Path | Literal["memory"]

_composition_cache: ContextVar[CompositionCache | None] = ContextVar(
    "resolvekit_retained_composition_cache", default=None
)


def retained_composition_cache() -> CompositionCache | None:
    """Return the composed SQLite cache leased by a retained open, if any."""
    return _composition_cache.get()


@contextmanager
def retained_inputs_only(
    composition_cache: CompositionCache | None = None,
) -> Iterator[None]:
    """Keep verified local metadata and derived SQLite within the retained open."""
    token = _retained_inputs_only.set(True)
    cache = _composition_cache.set(composition_cache)
    try:
        yield
    finally:
        _composition_cache.reset(cache)
        _retained_inputs_only.reset(token)


def _overlay_manifest_if_canonical(
    metadata: DataPackMetadata,
    path: Path,
) -> DataPackMetadata:
    """Apply manifest overrides to *metadata* if *path* is canonical.

    A path is canonical if it is where the manifest expects this ``module_id``.
    Any other directory keeps its own metadata.
    """
    if _retained_inputs_only.get():
        if metadata.distribution != "bundled" or metadata.remote_artifacts is not None:
            raise ValueError(
                f"Retained datapack {metadata.module_id!r} must use local data"
            )
        return metadata

    # Imported here because module_registry imports this module.
    from resolvekit._core.module_registry import (
        get_canonical_manifest_paths,
        get_manifest_overrides,
    )

    canonical = get_canonical_manifest_paths().get(metadata.module_id)
    if canonical is None:
        return metadata
    try:
        same_location = canonical == path or canonical.resolve() == path.resolve()
    except (OSError, RuntimeError):
        return metadata
    if not same_location:
        return metadata

    overrides = get_manifest_overrides().get(metadata.module_id)
    if not overrides:
        return metadata
    # model_copy(update=...) skips validation, which turns the nested
    # remote_artifacts dicts into models.
    return DataPackMetadata.model_validate({**metadata.model_dump(), **overrides})
