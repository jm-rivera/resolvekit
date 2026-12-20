"""Verify finalized SQLite artifacts before using them as catalogue inputs."""

import hashlib
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def file_generation(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _require_finalized(path: Path) -> None:
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        try:
            if sidecar.stat().st_size:
                raise ValueError(f"SQLite artifact has an active journal: {sidecar}")
        except FileNotFoundError:
            pass


@lru_cache(maxsize=32)
def _verified_digest(path: Path, generation: tuple[int, int, int, int, int]) -> str:
    # Reuse an already verified local generation within this process. A
    # persistent result always depends on the content digest, not a file stat.
    with path.open("rb") as file:
        if file_generation(os.fstat(file.fileno())) != generation:
            raise ValueError(f"SQLite artifact changed while opening: {path}")
        digest = hashlib.file_digest(file, "sha256").hexdigest()
        if file_generation(os.fstat(file.fileno())) != generation:
            raise ValueError(f"SQLite artifact changed while reading: {path}")
    return digest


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
        generation = file_generation(path.stat())
        digest = _verified_digest(path, generation)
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
            generation = file_generation(self.path.stat())
        except FileNotFoundError as exc:
            raise ValueError(
                f"SQLite artifact changed since verification: {self.path}"
            ) from exc
        if target != self.path or generation != self._generation:
            raise ValueError(f"SQLite artifact changed since verification: {self.path}")
