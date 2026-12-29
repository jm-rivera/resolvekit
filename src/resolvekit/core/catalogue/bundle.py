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
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic_core import from_json

from resolvekit.capabilities._declarations import (
    ConfidenceThreshold,
    DefaultMatching,
    Matcher,
    Selection,
)
from resolvekit.capabilities._saved import matchers_by_name, restore_matchers
from resolvekit.core.catalogue.identity import (
    ImplementationIdentity,
    canonical_json,
    implementation_identity,
    verify_registered_pack_types,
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
from resolvekit.core.errors import DataPackError
from resolvekit.core.errors_base import (
    BundleError,
    FingerprintError,
    MatcherBindingError,
    ResolvekitWarning,
)
from resolvekit.core.store.sqlite import SQLiteTuning
from resolvekit.core.util.normalization import NormalizationProfile, TextNormalizer
from resolvekit.core.util.saved_format import check_format_version
from resolvekit.core.util.sentinel import SentinelBlocklist

if TYPE_CHECKING:
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.catalogue.snapshot import Snapshot

_MANIFEST = "manifest.json"


_Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
_Identity = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
_ArtifactRole = Literal["calibrator", "model", "symspell"]


class _BundleOptions(BaseModel):
    """The saved options. A field added later needs a default, for older bundles."""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    routing_mode: RoutingMode
    max_query_length: int
    default_timeout: float | None
    default_to: str | list[str] | None
    on_missing: Literal["auto", "raise", "null"]
    # Read from bundles that an earlier development version exported. It stays
    # in the dump so that their options digest still matches.
    confidence_threshold: float | None = None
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
            routing_mode=RoutingMode(options.routing_mode),
            max_query_length=options.max_query_length,
            default_timeout=options.default_timeout,
            default_to=list(options.default_to)
            if isinstance(options.default_to, tuple)
            else options.default_to,
            on_missing=options.on_missing,
            # Validation leaves out the functions of matchers and rejects
            # declarations that have no JSON form.
            capabilities=cast("Selection | None", options.capabilities),
            normalizer=normalizer._profile if normalizer is not None else None,
            sentinels=sorted(sentinels._blocked) if sentinels is not None else None,
            cache_size=options.cache_size,
            sqlite_tuning=asdict(tuning) if tuning is not None else None,
            trace=bool(options.trace),
            warm=options.warm,
        )

    def open_options(self, matchers: Mapping[str, Matcher]) -> OpenOptions:
        capabilities = restore_matchers(self.capabilities, matchers)
        if self.confidence_threshold is not None:
            if capabilities is not None:
                raise BundleError(
                    "Bundle contains conflicting threshold and capability settings"
                )
            capabilities = (
                DefaultMatching(),
                ConfidenceThreshold(self.confidence_threshold),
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
            capabilities=capabilities,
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


class _FirstImplementation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    source: _Digest
    python: list[str | int] = Field(min_length=1)
    sqlite: str
    unicode: str
    packages: dict[str, str | None]
    parse_denylist: _Digest
    parse_spelling_exclusions: _Digest


class _FirstManifest(BaseModel):
    """The first format, whose identity only the exporting runtime could check."""

    model_config = ConfigDict(strict=True, extra="forbid")

    version: Literal[1]
    identity: _Identity
    implementation: _FirstImplementation
    options: _BundleOptions
    packs: list[_BundlePack] = Field(min_length=1)

    def upgrade(self) -> _BundleManifest:
        old = self.implementation
        name, *numbers = old.python
        versions = {
            "python": f"{name} {'.'.join(map(str, numbers))}",
            "sqlite": old.sqlite,
            "unicode": old.unicode,
            **old.packages,
        }
        return _BundleManifest(
            version=2,
            identity=self.identity,
            # The first format had one digest for all code, so no part of the code
            # equals the current one and the bundle always counts as different.
            implementation=ImplementationIdentity(versions=versions, code={}),
            options=self.options,
            options_digest=_options_digest(self.options.model_dump(mode="json")),
            packs=self.packs,
        )


def _options_digest(options: object) -> str:
    """Digest the options in their JSON form."""
    return hashlib.sha256(canonical_json(options)).hexdigest()


def _read_manifest(path: Path) -> _BundleManifest:
    content = path.read_bytes()
    found = from_json(content)
    if not isinstance(found, dict):
        raise BundleError("The bundle manifest is not a JSON object")
    version = found.get("version")
    check_format_version(version, kind="bundle", supported=(1, 2))
    if version == 1:
        return _FirstManifest.model_validate_json(content).upgrade()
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
                version=2,
                identity=snapshot.id,
                implementation=implementation_identity(selection.domains),
                options=options,
                options_digest=_options_digest(options.model_dump(mode="json")),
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
    strict: bool = False,
    matchers: Sequence[Matcher] = (),
) -> Resolver:
    """Open verified local data."""
    from inspect import getattr_static

    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.catalogue.selection import SharedDirectory

    # Only the standard loader guarantees that it checks these exact paths.
    # A custom constructor may redirect them, so verify before dispatch.
    standard_loader = getattr_static(cls, "from_datapacks") is getattr_static(
        Resolver, "from_datapacks"
    )
    supplied = matchers_by_name(matchers)
    root = Path(path).absolute()
    try:
        _directory(root)
        _regular_file(root / _MANIFEST)
        manifest = _read_manifest(root / _MANIFEST)
        options = manifest.options.open_options(supplied)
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
            return open_catalogue(
                cls,
                options,
                paths=paths,
                domains=domains,
                directories=(private,),
                cache=private.path / "composed",
                # The identity includes the runtime, so it can only match on the
                # same one. The digests are checked on every runtime.
                expected_id=None if differences else manifest.identity,
            )
    except MatcherBindingError:
        # The caller's matchers are at fault, and the bundle is valid.
        raise
    except (OSError, ValueError, TypeError, FingerprintError, DataPackError) as exc:
        raise BundleError(f"Cannot verify the resolver bundle: {exc}") from exc
