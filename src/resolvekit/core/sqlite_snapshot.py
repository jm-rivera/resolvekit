"""Verify finalized SQLite artifacts before using them as catalogue inputs."""

import hashlib
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_RELIABLE_CTIME = os.name != "nt"


def file_generation(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _database_generation(path: Path) -> tuple[int, int, int, int, int]:
    # Windows path stat and descriptor fstat need not describe the device
    # and timestamps identically. Compare like with like at every check.
    if not _RELIABLE_CTIME:
        with path.open("rb") as stream:
            return file_generation(os.fstat(stream.fileno()))
    return file_generation(path.stat())


def _require_finalized(path: Path) -> None:
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        try:
            if sidecar.stat().st_size:
                raise ValueError(f"SQLite artifact has an active journal: {sidecar}")
        except FileNotFoundError:
            pass


def _read_verified_digest(
    path: Path, generation: tuple[int, int, int, int, int]
) -> str:
    with path.open("rb") as file:
        if file_generation(os.fstat(file.fileno())) != generation:
            raise ValueError(f"SQLite artifact changed while opening: {path}")
        digest = hashlib.file_digest(file, "sha256").hexdigest()
        if file_generation(os.fstat(file.fileno())) != generation:
            raise ValueError(f"SQLite artifact changed while reading: {path}")
    return digest


# A persistent key always depends on content, even when this process has
# previously verified the local file generation.
_memoized_digest = lru_cache(maxsize=32)(_read_verified_digest)


@dataclass(frozen=True)
class SQLiteSnapshot:
    """Content and file generation of a finalized database."""

    path: Path
    digest: str
    _generation: tuple[int, int, int, int, int]
    _mount_path: Path

    @classmethod
    def capture(cls, path: Path) -> "SQLiteSnapshot":
        mount_path = path.absolute()
        path = mount_path.resolve(strict=True)
        _require_finalized(path)
        generation = _database_generation(path)
        # Windows ctime currently means creation time. Stat cannot identify
        # an in-place, same-size replacement with a restored mtime there.
        read_digest = _memoized_digest if _RELIABLE_CTIME else _read_verified_digest
        digest = read_digest(path, generation)
        snapshot = cls(path, digest, generation, mount_path)
        snapshot.assert_unchanged()
        return snapshot

    @property
    def uri(self) -> str:
        return self.path.as_uri() + "?mode=ro&immutable=1"

    def assert_unchanged(self) -> None:
        _require_finalized(self.path)
        try:
            target = self._mount_path.resolve(strict=True)
            generation = _database_generation(self.path)
        except FileNotFoundError as exc:
            raise ValueError(
                f"SQLite artifact changed since verification: {self.path}"
            ) from exc
        if target != self.path or generation != self._generation:
            raise ValueError(f"SQLite artifact changed since verification: {self.path}")
