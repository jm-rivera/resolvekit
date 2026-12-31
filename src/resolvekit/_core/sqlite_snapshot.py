"""Verify finalized SQLite artifacts before using them as catalogue inputs."""

import hashlib
import os
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

_RELIABLE_CTIME = os.name != "nt"

# A file is the same while its device, inode, size and mtime are.
FileGeneration = tuple[int, int, int, int]

# A generation and its ctime. Hard links and new permissions change the ctime
# and leave the content alone, and uv links the files of a wheel into each
# environment. So a new ctime alone means that the content has to be read again,
# and it does not mean that the file changed.
FileState = tuple[FileGeneration, int]

# Returns a digest an earlier check already established for this file
# state (a verified sidecar or manifest), or None to hash the file.
KnownDigest = Callable[[Path, FileState], str | None]


def file_generation(stat: os.stat_result) -> FileGeneration:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _database_stat(path: Path) -> os.stat_result:
    # Windows path stat and descriptor fstat need not describe the device
    # and timestamps identically. Compare like with like at every check.
    if not _RELIABLE_CTIME:
        with path.open("rb") as stream:
            return os.fstat(stream.fileno())
    return path.stat()


def _require_finalized(path: Path) -> None:
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        try:
            if sidecar.stat().st_size:
                raise ValueError(f"SQLite artifact has an active journal: {sidecar}")
        except FileNotFoundError:
            pass


def _read_verified_digest(path: Path, generation: FileGeneration) -> str:
    with path.open("rb") as file:
        if file_generation(os.fstat(file.fileno())) != generation:
            raise ValueError(f"SQLite artifact changed while opening: {path}")
        digest = hashlib.file_digest(file, "sha256").hexdigest()
        if file_generation(os.fstat(file.fileno())) != generation:
            raise ValueError(f"SQLite artifact changed while reading: {path}")
    return digest


# Digests established in this process, keyed by resolved path. A hit needs
# the same file state, so a modified or replaced file is hashed again.
# Temporary stores add new paths, so the memo keeps the newest entries only.
_VERIFIED_DIGESTS_MAX = 32
_verified_digests: OrderedDict[Path, tuple[FileState, str]] = OrderedDict()


@dataclass(frozen=True)
class SQLiteSnapshot:
    """Content and file generation of a finalized database."""

    path: Path
    digest: str
    generation: FileGeneration
    _mount_path: Path
    ctime_ns: int = field(compare=False)

    @classmethod
    def capture(
        cls, path: Path, *, known_digest: KnownDigest | None = None
    ) -> "SQLiteSnapshot":
        """Verify a finalized database and record its content digest.

        Args:
            path: Database file, possibly through a symlink.
            known_digest: Supplies a digest already established for the
                current file state, so the file is not read again.
        """
        mount_path = path.absolute()
        path = mount_path.resolve(strict=True)
        _require_finalized(path)
        stat = _database_stat(path)
        generation = file_generation(stat)
        state = (generation, stat.st_ctime_ns)
        digest = None
        # Windows ctime currently means creation time. Stat cannot identify
        # an in-place, same-size replacement with a restored mtime there, so
        # the process memo stays off. A caller's sidecar or manifest accepts
        # that risk the way remote packs do.
        record = _verified_digests.get(path) if _RELIABLE_CTIME else None
        if record is not None and record[0] == state:
            digest = record[1]
        if digest is None and known_digest is not None:
            digest = known_digest(path, state)
        if digest is None:
            digest = _read_verified_digest(path, generation)
        snapshot = cls(path, digest, generation, mount_path, stat.st_ctime_ns)
        snapshot.assert_unchanged()
        if _RELIABLE_CTIME:
            _verified_digests[path] = (state, digest)
            _verified_digests.move_to_end(path)
            if len(_verified_digests) > _VERIFIED_DIGESTS_MAX:
                _verified_digests.popitem(last=False)
        return snapshot

    @property
    def state(self) -> FileState:
        return self.generation, self.ctime_ns

    @property
    def size_bytes(self) -> int:
        return self.generation[2]

    @property
    def uri(self) -> str:
        return self.path.as_uri() + "?mode=ro&immutable=1"

    def assert_unchanged(self) -> None:
        _require_finalized(self.path)
        try:
            target = self._mount_path.resolve(strict=True)
            stat = _database_stat(self.path)
        except FileNotFoundError as exc:
            raise ValueError(
                f"SQLite artifact changed since verification: {self.path}"
            ) from exc
        if (
            target != self.path
            or file_generation(stat) != self.generation
            or (
                stat.st_ctime_ns != self.ctime_ns
                and _read_verified_digest(self.path, self.generation) != self.digest
            )
        ):
            raise ValueError(f"SQLite artifact changed since verification: {self.path}")
        # Threads that write this at the same time have all read the same content.
        object.__setattr__(self, "ctime_ns", stat.st_ctime_ns)
