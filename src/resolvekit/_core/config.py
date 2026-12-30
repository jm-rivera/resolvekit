"""Runtime configuration for resolvekit."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class _Unset:
    """The one value that stands for an argument the caller did not pass.

    Identity checks (``x is UNSET``) distinguish "omitted" from explicit None.
    """

    _instance: _Unset | None = None

    def __new__(cls) -> _Unset:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNSET"


UNSET: _Unset = _Unset()


@dataclass
class _Config:
    # None for a setting that configure() was not given.
    auto_download: bool | None = None
    cache_dir: Path | None = None


_config = _Config()


def configure(
    *,
    auto_download: bool | None | _Unset = UNSET,
    cache_dir: str | Path | None | _Unset = UNSET,
) -> None:
    """Configure resolvekit runtime behavior.

    Omitting a parameter leaves any previously configured value unchanged.

    Args:
        auto_download: If True, opening a resolver that names a remote module
            downloads its data when it is missing. ``None`` resets to the
            environment variable ``RESOLVEKIT_AUTO_DOWNLOAD``, and to disabled when
            it is unset.
            Omitting leaves the current setting unchanged.
        cache_dir: Custom cache directory for remote data packs.
            ``None`` resets to the platform default (removes any custom path).
            Omitting leaves the current setting unchanged.
    """
    if auto_download is not UNSET:
        _config.auto_download = None if auto_download is None else bool(auto_download)
    if cache_dir is not UNSET:
        # None resets to platform default (removes any custom path).
        _config.cache_dir = (
            Path(cache_dir) if cache_dir is not None else None  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        )


_FLAG_VALUES = {
    "1": True,
    "true": True,
    "yes": True,
    "on": True,
    "0": False,
    "false": False,
    "no": False,
    "off": False,
}


def _read_flag(variable: str) -> bool | None:
    """Read an environment variable that turns something on or off.

    Returns:
        The setting, or None when the variable is unset or empty.

    Raises:
        EnvironmentVariableError: If the variable has any other value.
    """
    value = os.environ.get(variable, "").strip()
    if not value:
        return None
    if (flag := _FLAG_VALUES.get(value.lower())) is None:
        # Importing the package loads this module, and few programs need the error.
        from resolvekit._core.errors_base import EnvironmentVariableError

        raise EnvironmentVariableError(variable, value, accepted=tuple(_FLAG_VALUES))
    return flag


def get_auto_download() -> bool:
    """Return whether auto-download is enabled."""
    if _config.auto_download is not None:
        return _config.auto_download
    return _read_flag("RESOLVEKIT_AUTO_DOWNLOAD") or False


def get_offline() -> bool:
    """Return whether offline mode is active (never attempt network)."""
    return _read_flag("RESOLVEKIT_OFFLINE") or False


def get_cache_dir() -> Path:
    """Return the cache directory for remote data packs."""
    if _config.cache_dir is not None:
        return _config.cache_dir

    env = os.environ.get("RESOLVEKIT_CACHE_DIR", "").strip()
    if env:
        return Path(env)

    return _default_cache_dir()


def _default_cache_dir() -> Path:
    """Return the platform-appropriate default cache directory."""
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "resolvekit"


def get_release_base_url() -> str | None:
    """Return the custom release base URL override, if set.

    URL shape contract: the returned value always ends with a trailing slash
    and points at the directory that contains release asset files.  Callers
    append the asset filename verbatim. The release preparation script uses
    the parent URL and appends the tag itself. At runtime the URL is::

        <RESOLVEKIT_RELEASE_BASE_URL><asset_filename>

    A missing trailing slash in ``RESOLVEKIT_RELEASE_BASE_URL`` is added
    automatically.

    Example::

        RESOLVEKIT_RELEASE_BASE_URL=https://my-mirror.example.com/releases/data-v2026.10/
    """
    raw = os.environ.get("RESOLVEKIT_RELEASE_BASE_URL", "").strip()
    if not raw:
        return None
    return raw if raw.endswith("/") else raw + "/"


def _reset_config() -> None:
    """Reset configuration to defaults (for testing)."""
    _config.auto_download = None
    _config.cache_dir = None
