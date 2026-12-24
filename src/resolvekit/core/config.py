"""Runtime configuration for resolvekit."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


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
    auto_download: bool = False
    cache_dir: Path | None = None
    default_to: str | tuple[str, ...] | None = None
    on_missing: Literal["raise", "null", "auto"] = "auto"


_config = _Config()


def configure(
    *,
    auto_download: bool | None | _Unset = UNSET,
    cache_dir: str | Path | None | _Unset = UNSET,
    default_to: str | list[str] | None | _Unset = UNSET,
    on_missing: Literal["raise", "null", "auto"] | object = UNSET,
) -> None:
    """Configure resolvekit runtime behavior.

    Omitting a parameter leaves any previously configured value unchanged.

    Args:
        auto_download: If True, remote packs are downloaded automatically
            when needed. ``None`` resets to the default (disabled).
            Omitting leaves the current setting unchanged.
        cache_dir: Custom cache directory for remote data packs.
            ``None`` resets to the platform default (removes any custom path).
            Omitting leaves the current setting unchanged.
        default_to: Default output code system or name variant for
            module-level resolve/bulk/snap (e.g. ``"iso3"``,
            ``["iso3", "name"]``, ``"name:fr"``). ``None`` clears the default
            so resolve() returns a raw ResolutionResult. Omitting leaves
            the current setting unchanged.
        on_missing: Miss policy for the default output chain.
            ``"auto"`` (default) = raise for scalar resolve/snap, null +
            ``UserWarning`` for bulk; ``"raise"`` always raises
            ``OutputMissingError``; ``"null"`` always returns ``None``.
            Omitting this argument leaves any previously configured policy
            unchanged.
    """
    if auto_download is not UNSET:
        # None resets to the dataclass default (disabled).
        _config.auto_download = (
            bool(auto_download) if auto_download is not None else False
        )
    if cache_dir is not UNSET:
        # None resets to platform default (removes any custom path).
        _config.cache_dir = (
            Path(cache_dir) if cache_dir is not None else None  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        )
    if not isinstance(default_to, _Unset):
        _config.default_to = (
            tuple(default_to) if isinstance(default_to, list) else default_to
        )
    if on_missing is not UNSET:
        _config.on_missing = on_missing  # type: ignore[assignment]  # ty: ignore[invalid-assignment]


def get_default_to() -> str | list[str] | None:
    """Return the configured default output spec (``default_to``)."""
    target = _config.default_to
    return list(target) if isinstance(target, tuple) else target


def get_on_missing() -> Literal["raise", "null", "auto"]:
    """Return the configured miss policy (``on_missing``)."""
    return _config.on_missing


def get_auto_download() -> bool:
    """Return whether auto-download is enabled."""
    env = os.environ.get("RESOLVEKIT_AUTO_DOWNLOAD", "").strip()
    if env in ("1", "true", "yes"):
        return True
    return _config.auto_download


def get_offline() -> bool:
    """Return whether offline mode is active (never attempt network)."""
    env = os.environ.get("RESOLVEKIT_OFFLINE", "").strip()
    return env in ("1", "true", "yes")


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
    _config.auto_download = False
    _config.cache_dir = None
    _config.default_to = None
    _config.on_missing = "auto"
