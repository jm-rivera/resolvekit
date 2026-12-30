"""Installed module discovery and explicit runtime registrations.

Discovery precedence (first occurrence wins on ``module_id`` conflict):

1. Bundled manifest at ``resolvekit/_data/manifest.json`` (authoritative).
2. Explicitly registered modules via :func:`register_module`.
3. ``resolvekit.modules`` entry points (for third-party distributions).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing
from functools import lru_cache
from importlib import metadata as importlib_metadata
from importlib import resources
from itertools import chain
from pathlib import Path
from typing import Any

from resolvekit._core.datapack import DataPackMetadata, _is_missing
from resolvekit._core.errors import (
    DataModuleNotFoundError,
    DataPackError,
    ModuleRegistryError,
    ResolverError,
)

__all__ = [
    "DataModuleNotFoundError",
    "ModuleRegistryError",
    "get_canonical_manifest_paths",
    "get_manifest_overrides",
    "get_module_path",
    "get_pinned_digests",
    "is_module_remote",
    "iter_manifest_entries",
    "list_available_modules",
    "load_module_metadata",
    "module_id_to_suffix",
    "register_module",
    "unregister_module",
]

logger = logging.getLogger(__name__)

_MODULE_ENTRYPOINT_GROUP = "resolvekit.modules"
_MANIFEST_FILENAME = "manifest.json"
# Fields where the manifest overrides metadata.json, because it may reclassify a
# pack after the build. Checksums override only for remote packs. A bundled
# pack's metadata.json is built together with its sqlite file.
_MANIFEST_DISTRIBUTION_FIELDS: tuple[str, ...] = (
    "distribution",
    "remote_artifacts",
)
_MANIFEST_REMOTE_ONLY_FIELDS: tuple[str, ...] = ("checksums",)
_registered: dict[str, Path] = {}


def module_id_to_suffix(module_id: str) -> str | None:
    """Return the directory name under ``_data/<domain>/`` for a module ID.

    ``geo.admin1`` gives ``admin1`` and ``geo.sub.thing`` gives ``sub_thing``.
    None if the ID has no ``.`` or nothing after it.
    """
    parts = module_id.split(".", 1)
    if len(parts) != 2 or not parts[1]:
        return None
    return parts[1].replace(".", "_")


def register_module(module_id: str, path: str | Path) -> None:
    """Register a module datapack directory for runtime discovery."""
    _registered[module_id] = Path(path)


def unregister_module(module_id: str) -> None:
    """Remove a previously registered module."""
    _registered.pop(module_id, None)


def get_module_path(module_id: str) -> Path:
    """Resolve one installed or explicitly registered module to its datapack path."""
    available = list_available_modules()
    if module_id in available:
        return available[module_id]
    raise missing_module_error(module_id, available)


def list_available_modules() -> dict[str, Path]:
    """List installed or explicitly registered module datapacks.

    Precedence order (first occurrence wins on ``module_id`` conflict):

    1. Entries in the bundled ``_data/manifest.json``.
    2. Modules registered with :func:`register_module`.
    3. ``resolvekit.modules`` entry points, for third-party packs.
    """
    available: dict[str, Path] = {}
    for module_id, path in _iter_module_dirs(skip=available.__contains__):
        try:
            if _holds_module(path, module_id):
                available[module_id] = path
        except DataPackError as exc:
            logger.warning("Skipping module '%s': %s", module_id, exc)
    return available


def _iter_module_dirs(*, skip: Callable[[str], bool]) -> Iterator[tuple[str, Path]]:
    """Yield module IDs with their directories, in precedence order.

    An entry point is not loaded when *skip* is true for its module ID.
    """
    for module_id, path in chain(_iter_manifest_modules(), _registered.items()):
        if not skip(module_id):
            yield module_id, path

    for entry_point in _iter_module_entry_points():
        if skip(entry_point.name):
            continue
        try:
            path = _load_module_path_from_entry_point(entry_point)
        except Exception as exc:  # pragma: no cover - defensive provider isolation
            logger.warning(
                "Skipping invalid ResolveKit module provider '%s': %s",
                entry_point.name,
                exc,
            )
            continue
        yield entry_point.name, path


def missing_module_error(
    module_id: str, available: Mapping[str, Path]
) -> ResolverError:
    """Return the error for a module that is not in *available*.

    An installed module that cannot be read gives the error that says why.
    """
    for _, path in _iter_module_dirs(skip=lambda found: found != module_id):
        try:
            _holds_module(path, module_id)
        except DataPackError as exc:
            return exc
    return DataModuleNotFoundError(module_id, searched=sorted(available))


def _iter_manifest_modules() -> Iterator[tuple[str, Path]]:
    """Yield ``(module_id, path)`` for every module listed in the bundled manifest."""
    for module_id, path, _entry in iter_manifest_entries():
        yield module_id, path


def iter_manifest_entries() -> Iterator[tuple[str, Path, dict[str, Any]]]:
    """Iterate ``(module_id, path, raw_entry)`` tuples from the bundled manifest.

    Tests that need a fresh read replace this function.
    """
    yield from _load_manifest_entries()


@lru_cache(maxsize=1)
def _load_manifest_entries() -> tuple[tuple[str, Path, dict[str, Any]], ...]:
    """Parse and validate ``_data/manifest.json`` once per process.

    Returns an empty tuple for a missing or malformed manifest. Logs and skips
    a malformed entry.
    """
    data_root = _locate_data_root()
    if data_root is None:
        return ()

    manifest_path = data_root / _MANIFEST_FILENAME
    if not manifest_path.is_file():
        return ()

    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to read ResolveKit manifest %s: %s", manifest_path, exc)
        return ()

    entries = payload.get("modules") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        logger.warning(
            "ResolveKit manifest %s has no 'modules' list; skipping manifest discovery",
            manifest_path,
        )
        return ()

    resolved: list[tuple[str, Path, dict[str, Any]]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            logger.warning("Skipping non-object manifest entry: %r", entry)
            continue
        module_id = entry.get("module_id")
        domain = entry.get("domain")
        if not isinstance(module_id, str) or not module_id:
            logger.warning("Skipping manifest entry without 'module_id': %r", entry)
            continue
        if not isinstance(domain, str) or not domain:
            logger.warning("Skipping manifest entry '%s' without 'domain'", module_id)
            continue

        suffix = module_id_to_suffix(module_id)
        if suffix is None:
            logger.warning(
                "Skipping manifest entry '%s': cannot derive on-disk suffix",
                module_id,
            )
            continue

        resolved.append((module_id, data_root / domain / suffix, entry))

    return tuple(resolved)


def modules_with_code_system(system: str) -> list[str]:
    """Return the shipped modules on this computer that have codes of *system*."""
    found = []
    for module_id, path, _entry in iter_manifest_entries():
        database = path / "entities.sqlite"
        if not database.is_file():
            continue
        uri = f"{database.as_uri()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            if connection.execute(
                "SELECT 1 FROM codes WHERE system = ? LIMIT 1", (system,)
            ).fetchone():
                found.append(module_id)
    return found


def get_manifest_overrides() -> dict[str, dict[str, Any]]:
    """Return ``{module_id: {field: value}}`` overrides from the bundled manifest.

    ``distribution`` and ``remote_artifacts`` always override. ``checksums``
    override only for remote packs, whose release asset the manifest describes.
    A bundled pack's own checksums stay, because a manifest older than a rebuild
    would fail verification.
    """
    overrides: dict[str, dict[str, Any]] = {}
    for module_id, _path, entry in iter_manifest_entries():
        module_overrides: dict[str, Any] = {}
        for field in _MANIFEST_DISTRIBUTION_FIELDS:
            if field in entry:
                module_overrides[field] = entry[field]
        if entry.get("distribution") == "remote":
            for field in _MANIFEST_REMOTE_ONLY_FIELDS:
                if field in entry:
                    module_overrides[field] = entry[field]
        if module_overrides:
            overrides[module_id] = module_overrides
    return overrides


def load_module_metadata(
    module_id: str,
    path: Path,
    *,
    overrides: dict[str, dict[str, Any]] | None = None,
) -> DataPackMetadata:
    """Load metadata.json with the manifest overrides applied.

    Use this, not ``DataPackMetadata.from_file``, before acting on distribution
    state, as for downloads, cache lookups and ``cache_status``.

    Args:
        module_id: Module ID, the manifest key.
        path: Datapack directory that holds ``metadata.json``.
        overrides: Result of ``get_manifest_overrides()``, if the caller has it.

    Returns:
        The validated metadata.
    """
    metadata = DataPackMetadata.from_file(path / "metadata.json")
    effective_overrides = (
        overrides if overrides is not None else get_manifest_overrides()
    )
    override = effective_overrides.get(module_id)
    if override:
        metadata = DataPackMetadata.model_validate(
            {**metadata.model_dump(), **override}
        )
    return metadata


def is_module_remote(module_id: str) -> bool:
    """Return True if *module_id* is a remote-distribution module.

    Reads the manifest, then ``metadata.json`` if the manifest does not say.
    Unknown modules count as bundled.
    """
    overrides = get_manifest_overrides()
    override = overrides.get(module_id)
    if override and "distribution" in override:
        return bool(override["distribution"] == "remote")

    try:
        available = list_available_modules()
    except Exception:  # pragma: no cover - defensive
        return False
    path = available.get(module_id)
    if path is None:
        return False
    try:
        metadata = DataPackMetadata.from_file(path / "metadata.json")
    except Exception:  # pragma: no cover - defensive
        return False
    return metadata.distribution == "remote"


def get_canonical_manifest_paths() -> dict[str, Path]:
    """Return ``{module_id: canonical_on_disk_path}`` for every manifest entry.

    Manifest overrides apply only to packs loaded from these paths.
    """
    return {module_id: path for module_id, path, _ in iter_manifest_entries()}


def get_pinned_digests() -> dict[str, str]:
    """Return ``{module_id: SHA-256}`` of the SQLite file of each manifest entry.

    An entry without a digest is left out.
    """
    digests: dict[str, str] = {}
    for module_id, _path, entry in iter_manifest_entries():
        if entry.get("distribution") == "remote":
            artifact = (entry.get("remote_artifacts") or {}).get("sqlite") or {}
            digest = artifact.get("sha256")
        else:
            digest = (entry.get("checksums") or {}).get("sqlite")
        if digest:
            digests[module_id] = digest.lower()
    return digests


def _locate_data_root() -> Path | None:
    """Return the path of resolvekit/_data/, or None if it is not a directory."""
    try:
        traversable = resources.files("resolvekit") / "_data"
    except (ModuleNotFoundError, FileNotFoundError):  # pragma: no cover - defensive
        return None

    try:
        candidate = Path(str(traversable))
    except TypeError:  # pragma: no cover - zipimport / non-path loader
        return None

    if not candidate.is_dir():
        return None
    return candidate


def _load_module_path_from_entry_point(entry_point: Any) -> Path:
    provider = entry_point.load()
    candidate = provider() if callable(provider) else provider
    if isinstance(candidate, Path):
        return candidate
    if isinstance(candidate, str):
        return Path(candidate)
    raise ModuleRegistryError(
        f"Module provider '{entry_point.name}' returned unsupported value: "
        f"{type(candidate).__name__}"
    )


def _iter_module_entry_points() -> list[Any]:
    # Parsing every distribution's entry points takes longer than looking for the
    # group's name in the files, and most environments have no such provider.
    if not any(
        _MODULE_ENTRYPOINT_GROUP in (distribution.read_text("entry_points.txt") or "")
        for distribution in importlib_metadata.distributions()
    ):
        return []
    entry_points = importlib_metadata.entry_points()
    if hasattr(entry_points, "select"):
        return list(entry_points.select(group=_MODULE_ENTRYPOINT_GROUP))
    return list(entry_points.get(_MODULE_ENTRYPOINT_GROUP, ()))


def _holds_module(path: Path, module_id: str) -> bool:
    """Tell whether *path* holds readable metadata of the module.

    Raises:
        ModuleRegistryError: The metadata file is there and cannot be read.
        DataPackError: The metadata needs another version of resolvekit.
    """
    metadata_path = path / "metadata.json"
    try:
        metadata = DataPackMetadata.from_file(metadata_path)
    except (OSError, RecursionError, TypeError, ValueError) as exc:
        if isinstance(exc, OSError) and _is_missing(exc):
            return False
        raise ModuleRegistryError(
            f"cannot read {metadata_path} of module '{module_id}': {exc}"
        ) from exc
    if metadata.module_id != module_id:
        return False
    metadata.check_readable()
    return True


def _reset_registrations() -> None:
    """Clear explicit module registrations (for testing)."""
    _registered.clear()


def _reset_manifest_cache() -> None:
    """Clear the cached manifest payload (for testing)."""
    _load_manifest_entries.cache_clear()
