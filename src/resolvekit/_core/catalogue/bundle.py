"""Transfer and replay a verified catalogue as data and JSON declarations."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import stat
import tempfile
import warnings
from collections.abc import Collection, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic_core import from_json

from resolvekit._core.catalogue.identity import (
    ImplementationIdentity,
    canonical_json,
    implementation_identity,
    verify_registered_pack_types,
)
from resolvekit._core.catalogue.opening import open_catalogue
from resolvekit._core.catalogue.options import OpenOptions
from resolvekit._core.catalogue.retained import (
    ARTIFACT_FILES,
    METADATA_FILE,
    SQLITE_FILE,
)
from resolvekit._core.datapack import ArtifactFile, DataPackMetadata
from resolvekit._core.errors import DataPackError
from resolvekit._core.errors_base import (
    BundleError,
    CapabilityBindingError,
    FingerprintError,
    ResolvekitWarning,
)
from resolvekit._core.store.composed_sqlite import TemporarySpaceError, is_write_failure
from resolvekit._core.store.memory_database import fits_in_memory, memory_available
from resolvekit._core.store.sqlite import SQLiteTuning
from resolvekit._core.util.normalization import NormalizationProfile, TextNormalizer
from resolvekit._core.util.saved_format import check_format_version
from resolvekit._core.util.sentinel import SentinelBlocklist
from resolvekit.capabilities._declarations import (
    Capability,
    Selection,
)
from resolvekit.capabilities._saved import (
    capability_classes,
    restore_capabilities,
)

if TYPE_CHECKING:
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.catalogue.selection import SharedDirectory
    from resolvekit._core.catalogue.snapshot import Snapshot

_MANIFEST = "manifest.json"


_Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
_Identity = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
_ArtifactRole = Literal["calibrator", "model", "symspell"]


class _BundleOptions(BaseModel):
    """The saved options. A field added later needs a default, for older bundles."""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    max_query_length: int
    default_timeout: float | None
    capabilities: Selection | None
    normalizer: NormalizationProfile | None
    sentinels: list[str] | None
    cache_size: int = Field(ge=0)
    sqlite_tuning: dict[str, int] | None
    trace: bool
    warm: bool

    @classmethod
    def from_options(cls, options: OpenOptions) -> _BundleOptions:
        normalizer = options.normalizer
        sentinels = options.sentinel_blocklist
        tuning = options.sqlite_tuning
        return cls(
            max_query_length=options.max_query_length,
            default_timeout=options.default_timeout,
            # Validation leaves out the classes of custom capabilities and rejects
            # settings that have no JSON form.
            capabilities=cast("Selection | None", options.capabilities),
            normalizer=normalizer._profile if normalizer is not None else None,
            sentinels=sorted(sentinels._blocked) if sentinels is not None else None,
            cache_size=options.cache_size,
            sqlite_tuning=asdict(tuning) if tuning is not None else None,
            trace=bool(options.trace),
            warm=options.warm,
        )

    def open_options(self, by_name: Mapping[str, type[Capability]]) -> OpenOptions:
        return OpenOptions(
            max_query_length=self.max_query_length,
            default_timeout=self.default_timeout,
            normalizer=TextNormalizer(self.normalizer)
            if self.normalizer is not None
            else None,
            sentinel_blocklist=SentinelBlocklist(replace=set(self.sentinels))
            if self.sentinels is not None
            else None,
            cache_size=self.cache_size,
            sqlite_tuning=SQLiteTuning(**self.sqlite_tuning)
            if self.sqlite_tuning is not None
            else None,
            trace=self.trace,
            warm=self.warm,
            capabilities=restore_capabilities(self.capabilities, by_name),
        )


class _BundlePack(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    metadata: _Digest
    sqlite: _Digest
    artifacts: dict[_ArtifactRole, _Digest]

    @property
    def files(self) -> dict[str, str]:
        return {
            METADATA_FILE: self.metadata,
            SQLITE_FILE: self.sqlite,
            **{ARTIFACT_FILES[role]: digest for role, digest in self.artifacts.items()},
        }


class _BundleManifest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    version: Literal[2]
    identity: _Identity
    implementation: ImplementationIdentity
    options: _BundleOptions
    # The identity covers the options too, but only the exporting runtime can check it.
    options_digest: _Digest
    packs: list[_BundlePack] = Field(min_length=1)
    # Whether records had no IDs of their own. Older bundles do not say.
    ids_follow_rows: bool = False


def _options_digest(options: object) -> str:
    """Digest the options in their JSON form."""
    return hashlib.sha256(canonical_json(options)).hexdigest()


def _read_manifest(path: Path) -> _BundleManifest:
    content = path.read_bytes()
    found = from_json(content)
    if not isinstance(found, dict):
        raise BundleError("The bundle manifest is not a JSON object")
    check_format_version(found.get("version"), kind="bundle", supported=(2,))
    manifest = _BundleManifest.model_validate_json(content)
    # The loaded options can have fields that did not exist at export.
    if _options_digest(found["options"]) != manifest.options_digest:
        raise BundleError("Bundle options differ from those exported")
    return manifest


def _regular_file(path: Path) -> None:
    if not stat.S_ISREG(path.stat(follow_symlinks=False).st_mode):
        raise BundleError(f"Expected a regular bundle file: {path.name}")


def _directory(path: Path) -> None:
    if not stat.S_ISDIR(path.stat(follow_symlinks=False).st_mode):
        raise BundleError(f"Expected a bundle directory: {path.name}")


def _check_names(directory: Path, expected: Collection[str], place: str) -> None:
    """Refuse a directory that lacks an expected file or holds another one."""
    found = {path.name for path in directory.iterdir()}
    problems = [
        f"{problem} in {place}: {', '.join(sorted(names))}"
        for problem, names in (
            ("Missing files", set(expected) - found),
            ("Unexpected files", found - set(expected)),
        )
        if names
    ]
    if problems:
        raise BundleError(". ".join(problems))


def _digest(path: Path) -> str:
    _regular_file(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _check_layout(directory: Path, entry: _BundlePack) -> None:
    _directory(directory)
    _check_names(directory, entry.files, f"bundle module {directory.name}")
    for filename in entry.files:
        _regular_file(directory / filename)


def _copy_pack(source: Path, destination: Path, entry: _BundlePack) -> None:
    _check_layout(source, entry)
    destination.mkdir()
    for filename in entry.files:
        shutil.copyfile(source / filename, destination / filename)


def _verify_pack(
    directory: Path, entry: _BundlePack, *, defer_payloads: bool
) -> tuple[DataPackMetadata, ArtifactFile]:
    """Check a pack against the manifest.

    Args:
        directory: Holds the files of the pack.
        entry: What the manifest records of them.
        defer_payloads: Whether to check only the metadata, and that it has the
            checksums of the manifest. DataPackLoader then verifies every payload
            once on the very objects used to open stores, before any runtime starts.

    Returns:
        The metadata, and the observation of its file, for a later check.
    """
    _check_layout(directory, entry)
    for filename, digest in entry.files.items():
        if filename != METADATA_FILE and defer_payloads:
            continue
        if _digest(directory / filename) != digest:
            raise BundleError(
                f"Bundle digest mismatch for module {directory.name}/{filename}"
            )
    observed = ArtifactFile.observe(directory / METADATA_FILE)
    if observed.digest != entry.metadata:
        raise BundleError(f"Bundle module {directory.name} changed while opening")
    metadata = DataPackMetadata.from_file(directory / METADATA_FILE)
    if (
        metadata.distribution != "bundled"
        or metadata.remote_artifacts is not None
        or metadata.store_type != "sqlite"
        or metadata.store_file != SQLITE_FILE
        or (metadata.artifacts or {})
        != {role: ARTIFACT_FILES[role] for role in entry.artifacts}
        or metadata.checksums != {"sqlite": entry.sqlite, **entry.artifacts}
    ):
        raise BundleError(
            f"Invalid local data declarations in bundle module {directory.name}"
        )
    return metadata, observed


def _changed(old: Mapping[str, str | None], new: Mapping[str, str | None]) -> list[str]:
    return [
        name
        for name in sorted(old.keys() | new.keys())
        if old.get(name) != new.get(name)
    ]


def _runtime_differences(
    bundled: ImplementationIdentity, current: ImplementationIdentity
) -> list[str]:
    """Name each version, with both values, and each part of the code that changed."""
    old, new = bundled.versions, current.versions
    return [
        *(
            f"{name} (bundle {old.get(name)}, runtime {new.get(name)})"
            for name in _changed(old, new)
        ),
        *(f"resolvekit code: {name}" for name in _changed(bundled.code, current.code)),
    ]


def _publish(source: Path, destination: Path) -> None:
    """Reserve the name with an empty directory, then rename over it.

    POSIX rename replaces a directory only while it is empty, so another
    writer's files are never lost. Readers may briefly see the placeholder.
    """
    if os.name == "nt":
        os.rename(source, destination)
        return
    os.mkdir(destination)
    try:
        os.rename(source, destination)
    except BaseException:
        with contextlib.suppress(OSError):
            os.rmdir(destination)
        raise


def export_bundle(snapshot: Snapshot, path: str | Path) -> Path:
    """Stage a self-contained directory, then publish it without overwrite."""
    target = Path(path).absolute()
    if os.path.lexists(target):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), target)
    release = snapshot._acquire()
    try:
        selection = snapshot._retained.selection
        selection.assert_unchanged()
        options = _BundleOptions.from_options(snapshot._options)
        with tempfile.TemporaryDirectory(
            prefix=".resolvekit-bundle-", dir=target.parent
        ) as temp:
            # The temporary directory is private to this user. Publish a child made
            # with the normal umask, so that other users can open the bundle.
            stage = Path(temp) / "bundle"
            stage.mkdir()
            entries = []
            for pack in selection.packs:
                entry = _BundlePack.model_validate(
                    {
                        "metadata": _digest(pack.load_path / METADATA_FILE),
                        "sqlite": pack.sqlite_snapshot.digest,
                        "artifacts": {
                            role: pack.verified_artifact(role).digest
                            for role in pack.metadata.artifacts or {}
                        },
                    }
                )
                copy = stage / pack.load_path.name
                _copy_pack(pack.load_path, copy, entry)
                _verify_pack(copy, entry, defer_payloads=False)
                entries.append(entry)
            selection.assert_unchanged()
            manifest = _BundleManifest(
                version=2,
                identity=snapshot.id,
                implementation=implementation_identity(selection.domains),
                options=options,
                options_digest=_options_digest(options.model_dump(mode="json")),
                packs=entries,
                ids_follow_rows=snapshot._ids_follow_rows,
            )
            (stage / _MANIFEST).write_bytes(
                canonical_json(manifest.model_dump(mode="json"))
            )
            _publish(stage, target)
    except FileExistsError:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise BundleError(f"Cannot export the verified bundle: {exc}") from exc
    finally:
        release()
    return target


def _private_copy(
    root: Path, manifest: _BundleManifest, cleanup: ExitStack, *, needed: int
) -> SharedDirectory:
    """Copy the packs to a temporary directory that the resolver removes.

    Raises:
        TemporarySpaceError: The directory is missing, read-only or full.
    """
    from resolvekit._core.catalogue.selection import SharedDirectory

    try:
        private = SharedDirectory(Path(tempfile.mkdtemp(prefix="resolvekit-bundle-")))
    except OSError as exc:
        raise TemporarySpaceError(exc, needed) from exc
    cleanup.callback(private.acquire())
    try:
        for index, entry in enumerate(manifest.packs):
            _copy_pack(root / str(index), private.path / str(index), entry)
    except OSError as exc:
        if not is_write_failure(exc):
            raise
        raise TemporarySpaceError(exc, needed) from exc
    return private


def _payload_bytes(root: Path, manifest: _BundleManifest) -> int:
    return sum(
        (root / str(index) / filename).stat().st_size
        for index, entry in enumerate(manifest.packs)
        for filename in entry.files
    )


def open_bundle(
    cls: type[Resolver],
    path: str | Path,
    *,
    strict: bool = False,
    capability_types: Sequence[type[Capability]] = (),
) -> Resolver:
    """Open verified local data.

    A bundle that fits in memory is read where it is, and its databases and spelling
    dictionaries are copied to memory when it opens. A larger one is copied to a
    private directory first. So later changes to the bundle cannot reach the answers.
    """
    from inspect import getattr_static

    from resolvekit._core.api.resolver import Resolver

    # Only the standard loader guarantees that it checks these exact paths.
    # A custom constructor may redirect them, so verify before dispatch.
    standard_loader = getattr_static(cls, "from_datapacks") is getattr_static(
        Resolver, "from_datapacks"
    )
    # What the caller supplies is checked first, because the bundle may be valid.
    by_name = capability_classes(capability_types)
    root = Path(path).absolute()
    try:
        _directory(root)
        _regular_file(root / _MANIFEST)
        manifest = _read_manifest(root / _MANIFEST)
        options = manifest.options.open_options(by_name)
        module_names = [str(index) for index in range(len(manifest.packs))]
        _check_names(root, [_MANIFEST, *module_names], "bundle directory")
        with ExitStack() as cleanup:
            for name, entry in zip(module_names, manifest.packs, strict=True):
                _check_layout(root / name, entry)
            private = None
            size = _payload_bytes(root, manifest)
            # Room for a private copy, the composed databases and their sorting.
            needed = 3 * size
            if not (standard_loader and memory_available() and fits_in_memory(size)):
                private = _private_copy(root, manifest, cleanup, needed=needed)
            directory = root if private is None else private.path
            paths = [directory / name for name in module_names]
            verified = [
                _verify_pack(path, entry, defer_payloads=standard_loader)
                for path, entry in zip(paths, manifest.packs, strict=True)
            ]
            metadata = [item for item, _ in verified]
            domains = list(dict.fromkeys(item.domain_pack_id for item in metadata))
            verify_registered_pack_types(domains)
            differences = _runtime_differences(
                manifest.implementation, implementation_identity(domains)
            )
            if differences:
                message = "The bundle was exported from a different runtime: "
                message += "; ".join(differences)
                if strict:
                    raise BundleError(message)
                warnings.warn(
                    f"{message}. Its answers may differ.",
                    ResolvekitWarning,
                    stacklevel=4,
                )
            try:
                opened = open_catalogue(
                    cls,
                    options,
                    paths=paths,
                    domains=domains,
                    directories=() if private is None else (private,),
                    cache="memory" if private is None else private.path / "composed",
                    # The identity includes the runtime, so it can only match on the
                    # same one. The digests are checked on every runtime.
                    expected_id=None if differences else manifest.identity,
                    ids_follow_rows=manifest.ids_follow_rows,
                )
            except TemporarySpaceError as exc:
                # It states the room for one domain.
                raise TemporarySpaceError(exc.error, needed) from exc
            try:
                # The loader read these files again after they were verified.
                for _, observed in verified:
                    observed.assert_unchanged()
            except BaseException:
                opened.close()
                raise
            return opened
    except CapabilityBindingError:
        # The caller's classes are at fault, and the bundle is valid.
        raise
    except (OSError, ValueError, TypeError, FingerprintError, DataPackError) as exc:
        raise BundleError(f"Cannot verify the resolver bundle: {exc}") from exc
