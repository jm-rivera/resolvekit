"""Remote datapack verification and publication."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from resolvekit._core.config import (
    get_auto_download,
    get_cache_dir,
    get_offline,
    get_release_base_url,
)
from resolvekit._core.datapack import (
    DataPackLoader,
    DataPackMetadata,
    RemoteArtifactSpec,
)
from resolvekit._core.errors import (
    DataPackError,
    DataPackNotAvailableError,
    DownloadError,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    # Imported where a download happens, as opening bundled data must not load it.
    import pooch

logger = logging.getLogger(__name__)

# Suffix of the files that record a verified hash and the file's stat.
_SIDECAR_SUFFIX = ".sha256"

_STAGE_PREFIX = ".stage-"
# A stage with no writes for this long belongs to a process that died.
_ABANDONED_STAGE_SECONDS = 24 * 60 * 60


def _chunked_sha256(path: Path) -> str:
    """Return the SHA-256 of a file, reading 1 MB at a time."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sidecar_path(asset_path: Path) -> Path:
    """Return ``<asset>.sha256``."""
    return asset_path.with_suffix(asset_path.suffix + _SIDECAR_SUFFIX)


def _write_sidecar(asset_path: Path, verified_hash: str) -> None:
    """Atomically record the verified hash, size and mtime of *asset_path*.

    Does nothing if the cache directory is read-only, so later checks rehash.
    """
    stat = asset_path.stat()
    record = {
        "version": 2,
        "hash": verified_hash.lower(),
        "size": stat.st_size,
        "mtime": stat.st_mtime,
    }
    sidecar = _sidecar_path(asset_path)
    tmp = sidecar.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(record), encoding="utf-8")
        os.replace(tmp, sidecar)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _fast_hash_check(asset_path: Path, expected_hash: str) -> bool:
    """Return True if the sidecar confirms *asset_path* still has *expected_hash*.

    Matching size and mtime are taken to mean unchanged bytes, so the file is not
    read. False, which leads to a rehash, when the sidecar is absent or stale.
    """
    sidecar = _sidecar_path(asset_path)
    if not sidecar.exists():
        return False
    try:
        record = json.loads(sidecar.read_text(encoding="utf-8"))
        # A sidecar of another version may hold a digest that was never checked
        # against the decompressed bytes.
        if not isinstance(record, dict) or record.get("version") != 2:
            return False
        stat = asset_path.stat()
        if record.get("size") != stat.st_size:
            return False
        if record.get("mtime") != stat.st_mtime:
            return False
        return record.get("hash") == expected_hash.lower()
    except (OSError, json.JSONDecodeError, KeyError):
        return False


# Digests verified in this process, keyed by absolute path. The stored stat
# key (device, inode, size, mtime_ns) must still match for a hit, so a file
# that is modified or replaced is hashed again. This keeps a read-only cache,
# where sidecars cannot be written, from rehashing every artifact on every
# ``is_cached`` call and again in ``DataPackLoader.load``.
_verified_digests: dict[Path, tuple[tuple[int, int, int, int], str]] = {}


def _file_digest(path: Path, *, expected: str) -> str:
    """Return the SHA-256 of *path*, hashing it only when no record covers it.

    Trusts, in order, a digest computed earlier in this process for the same
    file state and a v2 sidecar recording *expected*. Otherwise hashes the
    file, remembers the result and, when it matches *expected*, writes a
    sidecar. Callers compare the result with *expected*.
    """
    expected = expected.lower()
    stat = path.stat()
    stat_key = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    key = path.absolute()
    record = _verified_digests.get(key)
    if record is not None and record[0] == stat_key:
        return record[1]
    if _fast_hash_check(path, expected):
        digest = expected
    else:
        digest = _chunked_sha256(path)
        if digest == expected:
            _write_sidecar(path, digest)
    _verified_digests[key] = (stat_key, digest)
    return digest


def _forget_digests(root: Path) -> None:
    """Drop the recorded digests under *root* so the next check reads the files."""
    _verified_digests.clear()
    for sidecar in root.rglob(f"*{_SIDECAR_SUFFIX}"):
        with contextlib.suppress(OSError):
            sidecar.unlink()


def _module_cache_dir(module_id: str, *, cache_dir: Path | None = None) -> Path:
    return (cache_dir if cache_dir is not None else get_cache_dir()) / module_id


def _asset_fname(spec: RemoteArtifactSpec) -> str:
    return spec.url.rsplit("/", 1)[1]


def _local_filename(metadata: DataPackMetadata, artifact_type: str) -> str:
    if artifact_type == "sqlite":
        return metadata.store_file
    return (metadata.artifacts or {})[artifact_type]


def _artifact_url(spec: RemoteArtifactSpec) -> str:
    """Return the address to fetch, on the mirror if one is configured."""
    mirror = get_release_base_url()
    if mirror is None:
        return spec.url
    return mirror + _asset_fname(spec)


def _without_userinfo(text: str) -> str:
    """Remove the user name and password from each URL in *text*."""
    return re.sub(r"(?<=://)[^/?#\s]*@", "", text)


def _make_fetcher(spec: RemoteArtifactSpec, *, path: Path) -> pooch.Pooch:
    """Verify wire bytes and keep all Pooch output in the writer's staging area."""
    import pooch

    fname = _asset_fname(spec)
    return pooch.create(
        path=path,
        base_url=_artifact_url(spec).removesuffix(fname),
        registry={fname: f"sha256:{spec.gz_sha256}"},
    )


def _file_identity(metadata: DataPackMetadata) -> list[tuple[str, str, str]]:
    """Identify the unpacked files as sorted (role, local filename, SHA-256) rows.

    Descriptions, URLs and wire digests are left out, so a release that changes
    only those keeps using the data already on disk.
    """
    return sorted(
        (role, _local_filename(metadata, role), spec.sha256.lower())
        for role, spec in (metadata.remote_artifacts or {}).items()
    )


def _generations_dir(
    metadata: DataPackMetadata, *, cache_dir: Path | None = None
) -> Path:
    key = hashlib.sha256(json.dumps(_file_identity(metadata)).encode()).hexdigest()
    module_dir = _module_cache_dir(metadata.module_id, cache_dir=cache_dir)
    return module_dir / "generations" / key


def _published_generations(root: Path) -> list[Path]:
    try:
        paths = list(root.iterdir())
    except FileNotFoundError:
        return []
    return sorted(
        (path for path in paths if path.name.isascii() and path.name.isdecimal()),
        key=lambda path: int(path.name),
        reverse=True,
    )


def _verify_generation(path: Path, metadata: DataPackMetadata) -> None:
    """Check the files at *path* and that its own metadata describes them.

    The published metadata may come from another release of the same files.
    """
    published = DataPackMetadata.from_file(path / "metadata.json")
    if _file_identity(published) != _file_identity(metadata):
        raise ValueError(f"Cached metadata describes other files: {path}")
    # The path can be opened directly, which reads this metadata.
    published.check_readable()
    # Resolve the staged files directly. The public loader can redirect remote
    # metadata through the live cache, which would check the wrong generation.
    # The remote metadata makes this check share its digests with later loads.
    DataPackLoader()._load_local(metadata, path)


def _generation_is_verified(path: Path, metadata: DataPackMetadata) -> bool:
    try:
        _verify_generation(path, metadata)
    except (OSError, TypeError, ValueError, DataPackError):
        return False
    return True


def cached_module_path(
    metadata: DataPackMetadata, *, cache_dir: Path | None = None
) -> Path | None:
    """Find a complete verified local generation, including older flat caches.

    Args:
        metadata: Resolved metadata of a remote module.
        cache_dir: Cache to search instead of the configured one.
    """
    if not metadata.remote_artifacts:
        return None
    try:
        root = _generations_dir(metadata, cache_dir=cache_dir)
        for path in _published_generations(root):
            if _generation_is_verified(path, metadata):
                return path

        legacy = _module_cache_dir(metadata.module_id, cache_dir=cache_dir)
        DataPackLoader()._load_local(metadata, legacy)
    except (OSError, ValueError):
        return None
    return legacy


def local_module_path(metadata: DataPackMetadata, metadata_dir: Path) -> Path | None:
    """Find verified data in the cache or beside the metadata itself.

    A published generation keeps its remote metadata, so its directory must
    still open when the configured cache is a different one.
    """
    if (path := cached_module_path(metadata)) is not None:
        return path
    try:
        DataPackLoader()._load_local(metadata, metadata_dir)
    except (OSError, ValueError):
        return None
    return metadata_dir


def is_cached(metadata: DataPackMetadata) -> bool:
    """Check all declared artifacts without downloading."""
    return cached_module_path(metadata) is not None


def _holds_another_release(metadata: DataPackMetadata) -> bool:
    """Return whether the cache holds the module, but only as another release.

    Data that fails its checksum still counts as the release it was saved for.
    """
    if cached_module_path(metadata) is not None:
        return False
    module_dir = _module_cache_dir(metadata.module_id)
    current = _generations_dir(metadata)
    try:
        if any(
            path != current and _published_generations(path)
            for path in current.parent.glob("*/")
        ):
            return True
        flat = DataPackMetadata.from_file(module_dir / "metadata.json")
        return (module_dir / flat.store_file).exists() and (
            _file_identity(flat) != _file_identity(metadata)
        )
    except (OSError, TypeError, ValueError, DataPackError):
        return False


def data_not_available_error(
    missing: Sequence[DataPackMetadata],
) -> DataPackNotAvailableError:
    """Return the error for remote modules whose data is not in the cache."""
    return DataPackNotAvailableError(
        module_ids=[metadata.module_id for metadata in missing],
        total_size_mb=sum(m.download_size_mb or 0 for m in missing) or None,
        other_release_module_ids=[
            metadata.module_id
            for metadata in missing
            if _holds_another_release(metadata)
        ],
        offline=get_offline(),
    )


def ensure_datapack_ready(
    metadata: DataPackMetadata,
    package_datapack_dir: Path,
) -> Path:
    """Return local data or fetch the missing remote generation if configured."""
    if metadata.distribution == "bundled":
        return package_datapack_dir

    if (path := local_module_path(metadata, package_datapack_dir)) is not None:
        return path
    if get_offline() or not get_auto_download():
        raise data_not_available_error([metadata])
    return download_module_data(metadata)


def download_module_data(metadata: DataPackMetadata, *, force: bool = False) -> Path:
    """Fetch and verify all artifacts before making a new generation visible.

    Raises:
        DataPackNotAvailableError: If downloads are off.
        DataPackRuntimeVersionError: If the data requires a later resolvekit.
        IncompatibleVersionError: If its entity schema is not supported.
        DownloadError: If the download fails for any other reason, such as a file that
            cannot be fetched or arrives corrupt, or a cache that is not writable.
    """
    if not metadata.remote_artifacts:
        raise ValueError(f"Module {metadata.module_id!r} has no remote artifacts")
    if get_offline():
        raise data_not_available_error([metadata])
    metadata.check_readable()
    url = None
    try:
        remove_abandoned_stages(metadata.module_id)
        if not force and (path := cached_module_path(metadata)) is not None:
            return path

        root = _generations_dir(metadata)
        root.mkdir(parents=True, exist_ok=True)
        if force:
            _forget_digests(root)
        logger.info(
            "Downloading %s (%s MB total across %d artifact(s))...",
            metadata.module_id,
            metadata.download_size_mb or "?",
            len(metadata.remote_artifacts),
        )
        with tempfile.TemporaryDirectory(dir=root, prefix=_STAGE_PREFIX) as directory:
            # The temporary directory is private to this user. Publish a child made
            # with the normal umask so other users of a shared cache can read it.
            stage = Path(directory) / "pack"
            stage.mkdir()
            for artifact_type, spec in metadata.remote_artifacts.items():
                url = _artifact_url(spec)
                _download_one_artifact(metadata, artifact_type, spec, stage)
            url = None
            metadata.to_file(stage / "metadata.json")
            _verify_generation(stage, metadata)
            published = _publish_generation(stage, root, metadata)
    except Exception as error:
        # The libraries that fetch and unpack share no base class: ftplib.Error,
        # zlib.error and EOFError are not OSErrors.
        raise DownloadError(
            module_id=metadata.module_id,
            url=None if url is None else _without_userinfo(url),
            reason=_without_userinfo(str(error)),
        ) from error
    logger.info("Downloaded %s successfully.", metadata.module_id)
    return published


def remove_abandoned_stages(module_id: str) -> None:
    """Delete staging directories that a killed download left behind.

    Superseded generations stay, because another process may be reading them.
    """
    generations = _module_cache_dir(module_id) / "generations"
    remove_abandoned(generations.glob(f"*/{_STAGE_PREFIX}*"))


def remove_abandoned(stages: Iterable[Path]) -> None:
    """Delete the staging directories among *stages* whose process died."""
    cutoff = time.time() - _ABANDONED_STAGE_SECONDS
    for stage in stages:
        try:
            last_write = max(
                path.lstat().st_mtime for path in (stage, *stage.rglob("*"))
            )
        except OSError:
            continue  # Its owner is still publishing or cleaning up.
        if last_write < cutoff:
            shutil.rmtree(stage, ignore_errors=True)


def _publish_generation(stage: Path, root: Path, metadata: DataPackMetadata) -> Path:
    """Elect a verified winner using a directory rename on one filesystem."""
    generations = _published_generations(root)
    for path in generations:
        if _generation_is_verified(path, metadata):
            return path

    # A published directory is nonempty, so rename cannot overwrite a winner.
    # A repair gets a fresh slot while older readers retain their original paths.
    slot = int(generations[0].name) + 1 if generations else 0
    while True:
        target = root / str(slot)
        try:
            stage.rename(target)
        except OSError:
            if not target.exists():
                raise
            if _generation_is_verified(target, metadata):
                return target
            slot += 1
        else:
            return target


def _progressbar_available() -> bool:
    """Pooch's optional progress bar requires tqdm."""
    import importlib.util

    return importlib.util.find_spec("tqdm") is not None


def _download_one_artifact(
    metadata: DataPackMetadata,
    artifact_type: str,
    spec: RemoteArtifactSpec,
    stage: Path,
) -> None:
    """Fetch one wire artifact and place the expanded file in private staging."""
    import pooch

    target = stage / _local_filename(metadata, artifact_type)
    if not target.resolve().is_relative_to(stage.resolve()) or target == stage:
        raise ValueError(f"Artifact {artifact_type!r} escapes its datapack directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    fname = _asset_fname(spec)
    processor = pooch.Decompress() if fname.endswith(".gz") else None
    with tempfile.TemporaryDirectory(dir=stage, prefix=".fetch-") as directory:
        fetcher = _make_fetcher(spec, path=Path(directory))
        downloaded = fetcher.fetch(
            fname, progressbar=_progressbar_available(), processor=processor
        )
        if processor is None:
            # Pooch leaves an uncompressed download readable only by its owner.
            shutil.copyfile(downloaded, target)
        else:
            shutil.move(downloaded, target)
        expected = spec.sha256.lower()
        if (digest := _file_digest(target, expected=expected)) != expected:
            raise ValueError(
                f"Checksum mismatch for {artifact_type}: "
                f"expected {expected}, got {digest}"
            )


def clear_module_cache(module_id: str) -> None:
    """Delete the module's downloaded data, including all its generations."""
    cache_dir = _module_cache_dir(module_id)
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    _verified_digests.clear()


def clear_all_cache() -> None:
    """Delete the entire resolvekit cache directory."""
    cache_dir = get_cache_dir()
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    _verified_digests.clear()
