"""Transfer and replay a verified catalogue as data and JSON declarations."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from resolvekit.core.catalogue.identity import (
    canonical_json,
    implementation_identity,
)
from resolvekit.core.catalogue.opening import open_catalogue
from resolvekit.core.catalogue.options import OpenOptions
from resolvekit.core.catalogue.retained import (
    ARTIFACT_FILES,
    METADATA_FILE,
    SQLITE_FILE,
)
from resolvekit.core.datapack import DataPackMetadata
from resolvekit.core.engine import RoutingMode
from resolvekit.core.errors_base import BundleError, FingerprintError
from resolvekit.core.store.sqlite import SQLiteTuning
from resolvekit.core.util.normalization import NormalizationProfile, TextNormalizer
from resolvekit.core.util.sentinel import SentinelBlocklist

if TYPE_CHECKING:
    from resolvekit.capabilities import SourceCapability
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.catalogue.snapshot import Snapshot

_MANIFEST = "manifest.json"


_Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
_Identity = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
_ArtifactRole = Literal["calibrator", "model", "symspell"]


class _BundleOptions(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    routing_mode: RoutingMode
    max_query_length: int
    default_timeout: float | None
    default_to: str | list[str] | None
    on_missing: Literal["auto", "raise", "null"]
    confidence_threshold: float | None
    capabilities: list[dict[str, object]] | None
    normalizer: NormalizationProfile | None
    sentinels: list[str] | None
    cache_size: int = Field(ge=0)
    sqlite_tuning: dict[str, int] | None
    trace: bool
    warm: bool

    @classmethod
    def from_options(cls, options: OpenOptions) -> _BundleOptions:
        from resolvekit.capabilities._wire import encode_capabilities

        normalizer = options.normalizer
        sentinels = options.sentinel_blocklist
        capabilities = options.capabilities
        tuning = options.sqlite_tuning
        return cls(
            routing_mode=RoutingMode(options.routing_mode),
            max_query_length=options.max_query_length,
            default_timeout=options.default_timeout,
            default_to=list(options.default_to)
            if isinstance(options.default_to, tuple)
            else options.default_to,
            on_missing=options.on_missing,
            confidence_threshold=options.confidence_threshold,
            capabilities=encode_capabilities(tuple(capabilities))
            if capabilities is not None
            else None,
            normalizer=normalizer._profile if normalizer is not None else None,
            sentinels=sorted(sentinels._blocked) if sentinels is not None else None,
            cache_size=options.cache_size,
            sqlite_tuning=asdict(tuning) if tuning is not None else None,
            trace=bool(options.trace),
            warm=options.warm,
        )

    def open_options(
        self, extensions: Sequence[SourceCapability] | None
    ) -> OpenOptions:
        from resolvekit.capabilities._wire import bind_capabilities, decode_capabilities

        declarations = (
            decode_capabilities(self.capabilities)
            if self.capabilities is not None
            else ()
        )
        capabilities = bind_capabilities(
            declarations, extensions if extensions is not None else ()
        )

        if self.capabilities is not None and self.confidence_threshold is not None:
            raise BundleError(
                "Bundle contains conflicting threshold and capability settings"
            )
        return OpenOptions(
            routing_mode=self.routing_mode,
            max_query_length=self.max_query_length,
            default_timeout=self.default_timeout,
            default_to=tuple(self.default_to)
            if isinstance(self.default_to, list)
            else self.default_to,
            on_missing=self.on_missing,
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
            capabilities=capabilities if self.capabilities is not None else None,
            confidence_threshold=self.confidence_threshold,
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

    # A numeric Literal accepts True and 1.0 on some Pydantic versions.
    version: int = Field(strict=True, ge=1, le=1)
    identity: _Identity
    implementation: dict[str, Any]
    options: _BundleOptions
    packs: list[_BundlePack] = Field(min_length=1)


def _regular_file(path: Path) -> None:
    if not stat.S_ISREG(path.stat(follow_symlinks=False).st_mode):
        raise BundleError(f"Expected a regular bundle file: {path.name}")


def _directory(path: Path) -> None:
    if not stat.S_ISDIR(path.stat(follow_symlinks=False).st_mode):
        raise BundleError(f"Expected a bundle directory: {path.name}")


def _digest(path: Path) -> str:
    _regular_file(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _copy_pack(
    source: Path, destination: Path, entry: _BundlePack, *, defer_payloads: bool
) -> DataPackMetadata:
    _directory(source)
    files = entry.files
    if {file.name for file in source.iterdir()} != files.keys():
        raise BundleError(f"Unexpected files in bundle module {source.name}")
    destination.mkdir()
    for filename, digest in files.items():
        _regular_file(source / filename)
        target = destination / filename
        shutil.copyfile(source / filename, target)
        # On import, verify metadata here and require its checksums to match
        # the manifest below. DataPackLoader then verifies every payload once
        # on the very objects used to open stores, before any runtime starts.
        if defer_payloads and filename != METADATA_FILE:
            continue
        if _digest(target) != digest:
            raise BundleError(
                f"Bundle digest mismatch for module {source.name}/{filename}"
            )
    metadata = DataPackMetadata.from_file(destination / METADATA_FILE)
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
            f"Invalid local data declarations in bundle module {source.name}"
        )
    return metadata


def _differences(
    bundled: dict[str, Any], current: dict[str, Any], prefix: str = ""
) -> list[str]:
    """Name each runtime input that changed, with both values."""
    found = []
    for name in sorted(bundled.keys() | current.keys()):
        old, new = bundled.get(name), current.get(name)
        if isinstance(old, dict) and isinstance(new, dict):
            found += _differences(old, new, f"{prefix}{name}.")
        elif old != new:
            found.append(f"{prefix}{name} (bundle {old!r}, runtime {new!r})")
    return found


def _publish_over_placeholder(source: Path, destination: Path) -> None:
    """Reserve the name with an empty directory, then rename over it.

    POSIX rename replaces a directory only while it is empty, so another
    writer's files are never lost. Readers may briefly see the placeholder.
    """
    os.mkdir(destination)
    try:
        os.rename(source, destination)
    except BaseException:
        with contextlib.suppress(OSError):
            os.rmdir(destination)
        raise


def _publish(source: Path, destination: Path) -> None:
    """Publish a complete directory atomically without replacing an existing entry."""
    if os.name == "nt":
        os.rename(source, destination)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    raw_source, raw_destination = os.fsencode(source), os.fsencode(destination)
    if sys.platform == "darwin":
        result = libc.renamex_np(raw_source, raw_destination, 4)  # RENAME_EXCL
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        result = libc.renameat2(
            -100, raw_source, -100, raw_destination, 1
        )  # RENAME_NOREPLACE
    else:
        _publish_over_placeholder(source, destination)
        return
    if result != 0:
        error = ctypes.get_errno()
        # Old kernels and network filesystems reject the exclusive flag.
        if error in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOSYS):
            _publish_over_placeholder(source, destination)
            return
        raise OSError(error, os.strerror(error), destination)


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
            stage = Path(temp)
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
                _copy_pack(
                    pack.load_path,
                    stage / pack.load_path.name,
                    entry,
                    defer_payloads=False,
                )
                entries.append(entry)
            selection.assert_unchanged()
            manifest = _BundleManifest(
                version=1,
                identity=snapshot.id,
                implementation=implementation_identity(),
                options=options,
                packs=entries,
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


def open_bundle(
    cls: type[Resolver],
    path: str | Path,
    *,
    extensions: Sequence[SourceCapability] | None = None,
) -> Resolver:
    """Open verified local data with explicitly supplied trusted bindings."""
    from inspect import getattr_static

    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.catalogue.selection import SharedDirectory

    # Only the standard loader guarantees that it checks these exact paths.
    # A custom constructor may redirect them, so verify before dispatch.
    standard_loader = getattr_static(cls, "from_datapacks") is getattr_static(
        Resolver, "from_datapacks"
    )
    root = Path(path).absolute()
    try:
        _directory(root)
        _regular_file(root / _MANIFEST)
        manifest = _BundleManifest.model_validate_json((root / _MANIFEST).read_bytes())
        if differences := _differences(
            manifest.implementation, implementation_identity()
        ):
            raise BundleError(
                "Bundle implementation or dependencies differ from this runtime: "
                + "; ".join(differences)
            )
        options = manifest.options.open_options(extensions)
        module_names = [str(index) for index in range(len(manifest.packs))]
        if {path.name for path in root.iterdir()} != {_MANIFEST, *module_names}:
            raise BundleError("Unexpected files in bundle directory")
        with ExitStack() as cleanup:
            private = SharedDirectory(
                Path(tempfile.mkdtemp(prefix="resolvekit-bundle-"))
            )
            cleanup.callback(private.acquire())
            paths = [private.path / name for name in module_names]
            metadata = [
                _copy_pack(
                    root / name, destination, entry, defer_payloads=standard_loader
                )
                for name, destination, entry in zip(
                    module_names, paths, manifest.packs, strict=True
                )
            ]
            domains = list(dict.fromkeys(item.domain_pack_id for item in metadata))
            return open_catalogue(
                cls,
                options,
                paths=paths,
                domains=domains,
                directories=(private,),
                cache=private.path / "composed",
                expected_id=manifest.identity,
            )
    except (OSError, ValueError, TypeError, FingerprintError) as exc:
        raise BundleError(f"Cannot verify the resolver bundle: {exc}") from exc
