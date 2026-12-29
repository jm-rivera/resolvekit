"""Module discovery, dependency resolution, and remote-data availability checks.

``Resolver.from_modules`` and ``auto`` use these to find, filter and check the
datapacks to load.
"""

from __future__ import annotations

import logging
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING

from resolvekit.core.datapack import (
    DataPackMetadata,
    LoadedDataPack,
    _overlay_manifest_if_canonical,
)
from resolvekit.core.errors import (
    DataModuleNotFoundError,
    NoModulesInstalledError,
    OverlayConstraintError,
    UnknownDomainError,
    UnsupportedStoreError,
)
from resolvekit.core.module_registry import list_available_modules
from resolvekit.core.overlay_loader import OverlayLoader

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)

# Bundled modules that load only when the caller names them. An OECD channel of
# delivery has the same name as the provider or agency that runs it, so loading
# the channels by default would make those names ambiguous.
ON_REQUEST_MODULE_IDS = frozenset({"org.channels"})


def _resolve_datapack_path(path_or_name: str | Path) -> Path:
    """Resolve an explicit datapack path to a filesystem path."""
    p = Path(path_or_name)

    if isinstance(path_or_name, Path):
        return p

    if p.is_dir() and (p / "metadata.json").is_file():
        return p

    raise FileNotFoundError(
        f"Explicit datapack path not found or missing metadata.json: {path_or_name}. "
        "Use Resolver.from_modules() for installed module discovery."
    )


def _expand_datapack_input(path_or_name: str | Path) -> list[Path]:
    """Normalize a datapack input to a single explicit datapack directory."""
    return [_resolve_datapack_path(path_or_name)]


def _ensure_remote_data_available(
    datapack_paths: list[str | Path],
    pack_filter: set[str],
) -> None:
    """Pre-scan all datapacks and handle remote data availability.

    Scans all modules to find which are remote and uncached, then either
    batch-downloads them (if auto_download is enabled) or raises a single
    error listing ALL missing modules with total size.

    Only considers modules whose ``domain_pack_id`` is in *pack_filter*
    (when non-empty), matching the filtering that
    ``_load_and_separate_datapacks`` will apply later.
    """
    from resolvekit.core.config import get_auto_download, get_offline
    from resolvekit.core.remote import (
        data_not_available_error,
        download_module_data,
        local_module_path,
    )

    missing: list[DataPackMetadata] = []

    for path_or_name in datapack_paths:
        path = Path(path_or_name)
        meta_path = path / "metadata.json"
        if not meta_path.exists():
            continue
        # Match DataPackLoader.load: a local copy can share a manifest ID.
        metadata = _overlay_manifest_if_canonical(
            DataPackMetadata.from_file(meta_path), path
        )
        if pack_filter and metadata.domain_pack_id not in pack_filter:
            continue
        if metadata.distribution != "remote":
            continue
        if local_module_path(metadata, path) is not None:
            continue
        missing.append(metadata)

    if not missing:
        return

    if get_offline() or not get_auto_download():
        raise data_not_available_error(missing)

    logger.info(
        "Auto-downloading %d remote module(s): %s",
        len(missing),
        ", ".join(m.module_id for m in missing),
    )
    for metadata in missing:
        download_module_data(metadata)


def _load_and_separate_datapacks(
    datapack_paths: list[str | Path],
    pack_filter: set[str],
) -> tuple[dict[str, LoadedDataPack], dict[str, LoadedDataPack]]:
    """Load datapacks and separate into base and overlay packs.

    Only loads and validates datapacks whose domain is in pack_filter (if specified).
    This prevents validation errors for unrequested domains.

    Datapack paths must be explicit filesystem datapack paths.
    """
    from resolvekit.core.datapack import DataPackLoader

    loader = DataPackLoader()
    base_packs: dict[str, LoadedDataPack] = {}
    overlay_packs: dict[str, LoadedDataPack] = {}

    for path_or_name in datapack_paths:
        for resolved_path in _expand_datapack_input(path_or_name):
            # Filter before loading, so that excluded remote packs are not downloaded.
            if pack_filter:
                meta_path = resolved_path / "metadata.json"
                if meta_path.exists():
                    metadata = DataPackMetadata.from_file(meta_path)
                    if metadata.domain_pack_id not in pack_filter:
                        continue

            loaded = loader.load(resolved_path)

            if loaded.metadata.store_type != "sqlite":
                raise UnsupportedStoreError(loaded.metadata.store_type)

            module_id = loaded.module_id
            if module_id in base_packs or module_id in overlay_packs:
                raise OverlayConstraintError(
                    f"Duplicate datapack module ID {module_id!r}"
                )
            if loaded.metadata.is_overlay:
                overlay_packs[module_id] = loaded
            else:
                base_packs[module_id] = loaded

    return base_packs, overlay_packs


def _validate_module_dependencies(
    base_packs: dict[str, LoadedDataPack],
    overlay_packs: dict[str, LoadedDataPack],
    pack_filter: set[str],
) -> None:
    """Log any declared ``module_dependencies`` absent from the load set.

    ``module_dependencies`` are advisory cross-reference links. An explicit
    selection is final and ``auto()`` loads only data that ships with a package,
    so a missing dependency is not an error.

    An unknown module in the request raises ``DataModuleNotFoundError`` in
    :func:`_resolve_requested_module_paths`. The requirement of an overlay for
    its base is checked by :func:`_validate_overlay_relationships`.
    """
    available_module_ids = set(base_packs) | set(overlay_packs)
    for loaded in [*base_packs.values(), *overlay_packs.values()]:
        if pack_filter and loaded.pack_id not in pack_filter:
            continue

        missing = [
            module_id
            for module_id in loaded.metadata.module_dependencies
            if module_id not in available_module_ids
        ]
        if missing:
            logger.debug(
                "Module %s declares dependencies absent from the load set: %s "
                "(advisory; honoring authoritative selection)",
                loaded.module_id,
                ", ".join(sorted(missing)),
            )


def _validate_overlay_relationships(
    overlay_packs: dict[str, LoadedDataPack],
    base_packs: dict[str, LoadedDataPack],
    pack_filter: set[str],
) -> None:
    """Check that each overlay has its base, and that the two are compatible.

    Only validates overlays whose domain is in pack_filter (if specified).
    """
    OverlayLoader().validate_stack(
        base_packs,
        [
            overlay
            for overlay in overlay_packs.values()
            if not pack_filter or overlay.pack_id in pack_filter
        ],
    )


def _ships_with_package(metadata: DataPackMetadata, path: Path) -> bool:
    """Return whether the module's data is part of its installed package."""
    return metadata.distribution == "bundled" and (path / metadata.store_file).exists()


def _default_module_paths(
    available: dict[str, Path], domains: list[str] | None = None
) -> dict[str, Path]:
    """Return the paths of the modules that load when the caller names none.

    Only the installed packages decide this. Downloaded data never does, so the
    default resolver gives the same answers on every machine with these packages.

    An overlay stays selected when its base is not installed or has lost its data
    file. :func:`_validate_overlay_relationships` then names both.
    """
    from resolvekit.core.module_registry import (
        get_manifest_overrides,
        load_module_metadata,
    )

    overrides = get_manifest_overrides()
    installed = {
        module_id: load_module_metadata(module_id, path, overrides=overrides)
        for module_id, path in available.items()
    }
    shipped = {
        module_id
        for module_id, metadata in installed.items()
        if _ships_with_package(metadata, available[module_id])
    }
    selected: set[str] = set()
    for module_id, metadata in installed.items():
        if module_id not in shipped or module_id in ON_REQUEST_MODULE_IDS:
            continue
        if domains is not None and metadata.domain_pack_id not in domains:
            continue
        bases = metadata.base_module_ids or [] if metadata.is_overlay else []
        remote = [
            base
            for base in bases
            if base in installed and installed[base].distribution == "remote"
        ]
        if remote:
            logger.warning(
                "Module %s loads only by name, because it extends data that is "
                "downloaded separately: %s",
                module_id,
                ", ".join(remote),
            )
            continue
        selected.add(module_id)
        selected.update(shipped.intersection(bases))
    return _in_load_order(selected, available)


def _auto_domain_paths(domains: list[str]) -> list[str | Path]:
    """Return the default modules of some domains, in load order."""
    available = list_available_modules()
    if not available:
        raise NoModulesInstalledError()
    installed_domains = {
        DataPackMetadata.from_file(path / "metadata.json").domain_pack_id
        for path in available.values()
    }
    if missing := sorted(set(domains) - installed_domains):
        raise UnknownDomainError(missing, sorted(installed_domains))
    return list(_default_module_paths(available, domains).values())


def _resolve_requested_module_paths(
    module_ids: list[str] | None,
) -> dict[str, Path]:
    """Return the paths of the named modules, or of the default ones for ``None``."""
    available = list_available_modules()
    if module_ids is not None:
        return _module_paths_with_bases(module_ids, available)
    selected = _default_module_paths(available)
    if not selected:
        raise NoModulesInstalledError()
    return selected


def _module_paths_with_bases(
    module_ids: Iterable[str], available: dict[str, Path]
) -> dict[str, Path]:
    """Return the paths of modules and of the bases of overlays, in load order.

    The advisory ``module_dependencies`` are not followed.
    """
    from resolvekit.core.module_registry import (
        get_manifest_overrides,
        load_module_metadata,
    )

    manifest_overrides = get_manifest_overrides()
    resolved: dict[str, Path] = {}
    queue = deque(module_ids)
    while queue:
        module_id = queue.popleft()
        if module_id in resolved:
            continue
        if module_id not in available:
            raise DataModuleNotFoundError(module_id, searched=sorted(available))
        path = available[module_id]
        resolved[module_id] = path
        metadata = load_module_metadata(module_id, path, overrides=manifest_overrides)
        if metadata.is_overlay:
            queue.extend(metadata.base_module_ids or [])

    return _in_load_order(resolved, available)


def _in_load_order(
    module_ids: Iterable[str], available: dict[str, Path]
) -> dict[str, Path]:
    """Return the paths of the modules in an order that is the same on every host.

    The bundled modules keep their manifest order. Third-party ones follow by ID,
    because registration and entry-point enumeration can vary.
    """
    from resolvekit.core.module_registry import get_canonical_manifest_paths

    remaining = set(module_ids)
    manifest = [key for key in get_canonical_manifest_paths() if key in remaining]
    ordered = manifest + sorted(remaining.difference(manifest))
    return {key: available[key] for key in ordered}
