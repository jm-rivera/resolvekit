"""Public API for downloading and managing remote data packs."""

from __future__ import annotations

import logging
from pathlib import Path

from resolvekit._core.datapack import DataPackMetadata
from resolvekit._core.module_registry import (
    get_manifest_overrides,
    list_available_modules,
    load_module_metadata,
    missing_module_error,
)
from resolvekit._core.remote import (
    cached_module_path,
    clear_all_cache,
    clear_module_cache,
    download_module_data,
    remove_abandoned_stages,
)

logger = logging.getLogger(__name__)


def download(target: str, *, force: bool = False) -> dict[str, Path]:
    """Download remote module data.

    It loads only when named, as in
    ``Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])``.

    Args:
        target: Module ID (``"geo.cities"``) or domain (``"geo"``)
        force: Re-download even if cached

    Returns:
        Dict of module_id -> cache_path for downloaded modules

    Raises:
        DataPackNotAvailableError: If ``RESOLVEKIT_OFFLINE`` is on.
        DownloadError: If the download fails for any reason.
    """
    return _download_modules(_resolve_download_targets(target), force=force)


def download_all(*, force: bool = False) -> dict[str, Path]:
    """Download all installed remote modules. They load only when named."""
    available = list_available_modules()
    overrides = get_manifest_overrides()
    modules = {
        module_id: (load_module_metadata(module_id, path, overrides=overrides), path)
        for module_id, path in available.items()
    }
    return _download_modules(modules, force=force)


def _download_modules(
    modules: dict[str, tuple[DataPackMetadata, Path]],
    *,
    force: bool,
) -> dict[str, Path]:
    """Download each remote module and return its cache path."""
    results: dict[str, Path] = {}
    for module_id, (metadata, _) in modules.items():
        if metadata.distribution != "remote":
            logger.debug("Skipping bundled module %s", module_id)
            continue
        if not force and (path := cached_module_path(metadata)) is not None:
            logger.info("Module %s already cached, skipping.", module_id)
            remove_abandoned_stages(module_id)
        else:
            path = download_module_data(metadata, force=force)
        results[module_id] = path
    return results


def clear_cache(target: str | None = None) -> None:
    """Clear cached module data.

    Args:
        target: Module ID to clear, or None to clear all.
    """
    if target is None:
        clear_all_cache()
    else:
        clear_module_cache(target)


def _resolve_download_targets(
    target: str,
) -> dict[str, tuple[DataPackMetadata, Path]]:
    """Return the metadata and path of each module that *target* names."""
    available = list_available_modules()
    overrides = get_manifest_overrides()
    modules: dict[str, tuple[DataPackMetadata, Path]] = {}

    if target in available:
        path = available[target]
        metadata = load_module_metadata(target, path, overrides=overrides)
        modules[target] = (metadata, path)
        return modules

    prefix = target + "."
    for module_id, path in available.items():
        if module_id.startswith(prefix):
            metadata = load_module_metadata(module_id, path, overrides=overrides)
            modules[module_id] = (metadata, path)

    if not modules:
        raise missing_module_error(target, available)

    return modules
