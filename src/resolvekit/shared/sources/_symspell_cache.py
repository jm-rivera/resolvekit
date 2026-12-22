"""Authenticated local storage for compiled SymSpell dictionaries.

Only bytes derived in this process can be authenticated for later reuse.
The per-user key lives outside the configurable cache and is never exported.
``RESOLVEKIT_KEY_DIR`` moves it when the home directory is read-only or shared.
"""

import contextlib
import hashlib
import hmac
import logging
import os
import secrets
import stat
import struct
import tempfile
from collections.abc import Callable
from functools import cache
from pathlib import Path

logger = logging.getLogger(__name__)

_KEY_SIZE = 32
_TAG_SIZE = 32
_TAG_CONTEXT = b"resolvekit:symspell:compiled:v1\0"
_METADATA = struct.Struct(">Q32s")
_READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


def _configured_key_dir() -> Path | None:
    configured = os.environ.get("RESOLVEKIT_KEY_DIR", "").strip()
    return Path(configured).absolute() if configured else None


def _key_path() -> Path:
    directory = _configured_key_dir() or Path.home() / ".resolvekit"
    return directory / "compiled-cache-key-v1"


@cache
def _warn_cache_disabled() -> None:
    logger.warning(
        "The compiled SymSpell cache is off because no private directory is "
        "available for its key, so every process rebuilds its dictionaries. Set "
        "RESOLVEKIT_KEY_DIR to a directory only this user can access (mode 0700)."
    )


def _controlled_directory(path: Path, *, private: bool) -> bool:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or path.is_junction():
        return False
    # Windows inherits ACLs from the current user's home. Reject junctions
    # above and symlinks through lstat so the key stays within that boundary.
    getuid = getattr(os, "getuid", None)
    if getuid is None:
        return True
    mask = 0o077 if private else 0o022
    return info.st_uid == getuid() and not info.st_mode & mask


def _read_key(path: Path) -> bytes | None:
    expected = path.lstat()
    if not stat.S_ISREG(expected.st_mode):
        return None
    with os.fdopen(os.open(path, _READ_FLAGS), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not os.path.samestat(expected, info):
            return None
        getuid = getattr(os, "getuid", None)
        if getuid is not None and (info.st_uid != getuid() or info.st_mode & 0o077):
            return None
        key = stream.read(_KEY_SIZE + 1)
    return key if len(key) == _KEY_SIZE else None


def _authentication_key(*, create: bool) -> bytes | None:
    try:
        path = _key_path()
        # A configured directory may sit under a shared parent such as /tmp.
        # Its own owner and mode, checked below, are what protect the key.
        if _configured_key_dir() is None and not _controlled_directory(
            path.parent.parent, private=False
        ):
            return None
        if create:
            path.parent.mkdir(mode=0o700, exist_ok=True)
        if not _controlled_directory(path.parent, private=True):
            return None
        try:
            return _read_key(path)
        except FileNotFoundError:
            if not create:
                return None

        # A concurrent reader or writer sees no key or a complete key. A
        # concurrent winner keeps its key, so all processes agree on it.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(secrets.token_bytes(_KEY_SIZE))
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                with contextlib.suppress(FileExistsError):
                    os.link(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return _read_key(path)
    except (OSError, RuntimeError):
        return None


def _authentication_tag(key: bytes, path: Path, metadata: bytes) -> bytes:
    authenticator = hmac.new(key, _TAG_CONTEXT, "sha256")
    # The filename contains the derivation identity. A valid cached payload
    # cannot be reused under a different recipe, including a different origin.
    authenticator.update(os.fsencode(path.name))
    authenticator.update(b"\0")
    authenticator.update(metadata)
    return authenticator.digest()


def read_authenticated_cache(path: Path) -> bytes | None:
    """Return the exact authenticated bytes, or treat the entry as a miss."""
    key = _authentication_key(create=False)
    if key is None:
        return None
    with os.fdopen(os.open(path, _READ_FLAGS), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            return None
        metadata = stream.read(_METADATA.size)
        supplied_tag = stream.read(_TAG_SIZE)
        if len(metadata) != _METADATA.size or not hmac.compare_digest(
            supplied_tag, _authentication_tag(key, path, metadata)
        ):
            return None
        # Authenticate the size and expected digest before allocating the payload.
        size, expected_digest = _METADATA.unpack(metadata)
        if info.st_size != _METADATA.size + _TAG_SIZE + size:
            return None
        payload = stream.read(size)
    if len(payload) == size and hmac.compare_digest(
        hashlib.sha256(payload).digest(), expected_digest
    ):
        return payload
    return None


def write_authenticated_cache(
    path: Path, temporary: Path, serialize: Callable[[], object]
) -> bool:
    """Atomically publish a tag with locally derived bytes from memory."""
    key = _authentication_key(create=True)
    if key is None:
        _warn_cache_disabled()
        return False
    payload = serialize()
    if not isinstance(payload, bytes):
        return False
    metadata = _METADATA.pack(len(payload), hashlib.sha256(payload).digest())
    stream = temporary.open("xb")
    try:
        with stream:
            stream.write(metadata)
            stream.write(_authentication_tag(key, path, metadata))
            stream.write(payload)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return True
