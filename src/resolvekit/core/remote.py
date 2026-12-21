"""Remote datapack verification and publication."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import tempfile
from pathlib import Path

import pooch

from resolvekit.core.config import (
    get_auto_download,
    get_cache_dir,
    get_offline,
    get_release_base_url,
)
from resolvekit.core.datapack import (
    DataPackLoader,
    DataPackMetadata,
    RemoteArtifactSpec,
)
from resolvekit.core.errors import DataPackNotAvailableError

logger = logging.getLogger(__name__)

# Sidecar filename suffix for hash + stat records.
_SIDECAR_SUFFIX = ".sha256"


def _chunked_sha256(path: Path) -> str:
    """Compute SHA-256 of a file using chunked reads (1 MB) to avoid loading large files into RAM."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sidecar_path(asset_path: Path) -> Path:
    """Return the sidecar path for *asset_path* (``<asset>.sha256``)."""
    return asset_path.with_suffix(asset_path.suffix + _SIDECAR_SUFFIX)


def _write_sidecar(asset_path: Path, verified_hash: str) -> None:
    """Write a sidecar file recording the verified hash, size, and mtime of *asset_path*.

    Written atomically via a temp-file rename so a partial write is never
    visible to a concurrent reader. Silently skips if the cache directory is
    read-only — callers then fall back to a full rehash.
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
        # Read-only cache dir or other filesystem restriction — degrade
        # gracefully; is_cached will fall back to a full rehash.
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _fast_hash_check(asset_path: Path, expected_hash: str) -> bool:
    """Return True if the sidecar confirms *asset_path* still has *expected_hash*.

    Fast path: if the sidecar exists and its recorded size + mtime match the
    current stat, we can trust the recorded hash without re-reading the file.
    This is safe because any in-place modification of a file advances its mtime
    on all major filesystems; a size change is a second independent signal.
    Together, size + mtime uniquely identify the file state for our purposes —
    if both still match the sidecar, the bytes are unchanged.

    Returns False (triggering a full rehash) when the sidecar is absent or
    stale, so corruption or replacement is always caught.
    """
    sidecar = _sidecar_path(asset_path)
    if not sidecar.exists():
        return False
    try:
        record = json.loads(sidecar.read_text(encoding="utf-8"))
        # Earlier releases recorded the expected digest without checking
        # the decompressed bytes. Rehash those files once on upgrade.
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


def _module_cache_dir(module_id: str) -> Path:
    return get_cache_dir() / module_id


def _asset_fname(spec: RemoteArtifactSpec) -> str:
    return spec.url.rsplit("/", 1)[1]


def _local_filename(metadata: DataPackMetadata, artifact_type: str) -> str:
    if artifact_type == "sqlite":
        return metadata.store_file
    return (metadata.artifacts or {})[artifact_type]


def _make_fetcher(spec: RemoteArtifactSpec, *, path: Path) -> pooch.Pooch:
    """Verify wire bytes and keep all Pooch output in the writer's staging area."""
    fname = _asset_fname(spec)
    override = get_release_base_url()
    base_url = override if override is not None else spec.url[: -len(fname)]
    return pooch.create(
        path=path,
        base_url=base_url,
        registry={fname: f"sha256:{spec.gz_sha256}"},
    )


def _local_metadata(metadata: DataPackMetadata) -> DataPackMetadata:
    """Describe the verified unpacked files so their directory can open offline."""
    checksums = dict(metadata.checksums or {})
    checksums.update(
        (role, spec.sha256) for role, spec in (metadata.remote_artifacts or {}).items()
    )
    return metadata.model_copy(
        update={
            "distribution": "bundled",
            "checksums": checksums,
            "remote_artifacts": None,
        }
    )


def _generations_dir(metadata: DataPackMetadata) -> Path:
    payload = json.dumps(metadata.model_dump(mode="json"), sort_keys=True)
    key = hashlib.sha256(payload.encode()).hexdigest()
    return _module_cache_dir(metadata.module_id) / "generations" / key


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
    if DataPackMetadata.from_file(path / "metadata.json") != _local_metadata(metadata):
        raise ValueError(f"Cached metadata differs from the resolved datapack: {path}")
    # Resolve the staged files directly. The public loader can redirect remote
    # metadata through the live cache, which would check the wrong generation.
    # The remote metadata makes this check share its digests with later loads.
    DataPackLoader()._load_local(metadata, path)


def _generation_is_verified(path: Path, metadata: DataPackMetadata) -> bool:
    try:
        _verify_generation(path, metadata)
    except (OSError, TypeError, ValueError):
        return False
    return True


def cached_module_path(metadata: DataPackMetadata) -> Path | None:
    """Find a complete verified local generation, including older flat caches."""
    if not metadata.remote_artifacts:
        return None
    try:
        for path in _published_generations(_generations_dir(metadata)):
            if _generation_is_verified(path, metadata):
                return path

        legacy = _module_cache_dir(metadata.module_id)
        DataPackLoader()._load_local(metadata, legacy)
    except (OSError, ValueError):
        return None
    return legacy


def is_cached(metadata: DataPackMetadata) -> bool:
    """Check all declared artifacts without downloading."""
    return cached_module_path(metadata) is not None


def ensure_datapack_ready(
    metadata: DataPackMetadata,
    package_datapack_dir: Path,
) -> Path:
    """Return local data or fetch the missing remote generation if configured."""
    if metadata.distribution == "bundled":
        return package_datapack_dir

    if (path := cached_module_path(metadata)) is not None:
        return path
    if get_offline() or not get_auto_download():
        raise DataPackNotAvailableError(
            module_ids=[metadata.module_id],
            total_size_mb=metadata.download_size_mb,
        )
    return download_module_data(metadata)


def download_module_data(metadata: DataPackMetadata, *, force: bool = False) -> Path:
    """Fetch and verify all artifacts before making a new generation visible."""
    if not metadata.remote_artifacts:
        raise ValueError(f"Module {metadata.module_id!r} has no remote artifacts")
    if get_offline():
        raise DataPackNotAvailableError(
            module_ids=[metadata.module_id],
            total_size_mb=metadata.download_size_mb,
        )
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
    with tempfile.TemporaryDirectory(dir=root, prefix=".stage-") as directory:
        stage = Path(directory)
        for artifact_type, spec in metadata.remote_artifacts.items():
            _download_one_artifact(metadata, artifact_type, spec, stage)
        _local_metadata(metadata).to_file(stage / "metadata.json")
        _verify_generation(stage, metadata)
        published = _publish_generation(stage, root, metadata)
    logger.info("Downloaded %s successfully.", metadata.module_id)
    return published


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
        shutil.move(downloaded, target)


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
