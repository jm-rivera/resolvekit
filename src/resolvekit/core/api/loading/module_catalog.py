"""Module discovery, dependency resolution, and remote-data availability checks.

These helpers are called during ``Resolver.from_modules`` / ``auto``
construction to find, filter, and validate the set of datapacks to load.
"""

from __future__ import annotations

import logging
from collections import deque
from pathlib import Path

from resolvekit.core.datapack import (
    DataPackMetadata,
    LoadedDataPack,
    _overlay_manifest_if_canonical,
)
from resolvekit.core.errors import (
    DataModuleNotFoundError,
    DataPackNotAvailableError,
    NoModulesInstalledError,
    OverlayConstraintError,
    UnknownDomainError,
    UnsupportedStoreError,
)
from resolvekit.core.module_registry import list_available_modules
from resolvekit.core.overlay_loader import OverlayLoader

logger = logging.getLogger(__name__)

# Bundled modules that load only when the caller names them. An OECD channel of
# delivery has the same name as the provider or agency that runs it, so loading
# the channels by default would make those names ambiguous.
ON_REQUEST_MODULE_IDS = frozenset({"org.channels"})


def _resolve_datapack_path(path_or_name: str | Path) -> Path:
    """Resolve an explicit datapack path to a filesystem path."""
    p = Path(path_or_name)

    # Path objects are always treated as filesystem paths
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
        module_ids = [m.module_id for m in missing]
        total_mb = sum(m.download_size_mb or 0 for m in missing)
        raise DataPackNotAvailableError(
            module_ids=module_ids,
            total_size_mb=total_mb or None,
        )

    # Auto-download all missing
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
            # Check filter BEFORE loading to avoid triggering downloads
            # for excluded remote packs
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

    ``module_dependencies`` are advisory cross-reference links, not hard load
    requirements. An explicit selection is authoritative and ``auto()`` loads
    whatever is locally available, so a declared dependency not being in the
    load set is expected — partial loads are first-class, a deployed image may
    ship a subset, and a dependency may simply not be installed in this
    environment. None of that is an error here; it is logged for diagnostics.

    (Naming an unknown module in the *request* is a different matter — that
    raises ``DataModuleNotFoundError`` from :func:`_resolve_requested_module_paths`.
    Hard structural requirements, overlay → base, are enforced separately by
    :func:`_validate_overlay_relationships`.)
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
    """Validate overlay → base relationships exist and are compatible.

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


def _module_data_locally_available(
    module_id: str,
    path: Path,
    manifest_overrides: dict[str, dict[str, object]],
) -> bool:
    """Return True if the module's sqlite is present on disk or in cache.

    Used by ``Resolver.auto()`` / ``from_modules(None)`` to silently skip
    remote modules the user hasn't opted into downloading.
    """
    from resolvekit.core.module_registry import load_module_metadata
    from resolvekit.core.remote import is_cached

    if not (path / "metadata.json").exists():
        return False
    metadata = load_module_metadata(module_id, path, overrides=manifest_overrides)
    if metadata.distribution == "bundled":
        return (path / metadata.store_file).exists()
    return is_cached(metadata)


def _auto_domain_paths(domains: list[str]) -> list[str | Path]:
    """Select locally available modules for a domain-filtered automatic open."""
    from resolvekit.core.module_registry import get_manifest_overrides

    available = list_available_modules()
    if not available:
        raise NoModulesInstalledError()
    manifest_overrides = get_manifest_overrides()
    domain_set = set(domains)
    available_domains: set[str] = set()
    filtered_paths: list[str | Path] = []
    for module_id, path in available.items():
        meta = DataPackMetadata.from_file(path / "metadata.json")
        available_domains.add(meta.domain_pack_id)
        if (
            meta.domain_pack_id in domain_set
            and module_id not in ON_REQUEST_MODULE_IDS
            and _module_data_locally_available(module_id, path, manifest_overrides)
        ):
            filtered_paths.append(path)
    missing_domains = sorted(domain_set - available_domains)
    if missing_domains:
        raise UnknownDomainError(missing_domains, sorted(available_domains))
    return filtered_paths


def _resolve_requested_module_paths(
    module_ids: list[str] | None,
) -> dict[str, Path]:
    from resolvekit.core.module_registry import (
        get_manifest_overrides,
        load_module_metadata,
    )

    available = list_available_modules()
    manifest_overrides = get_manifest_overrides()
    auto_mode = module_ids is None
    if auto_mode:
        if not available:
            raise NoModulesInstalledError()
        # For ``Resolver.auto()`` / ``from_modules(None)`` we only pick up
        # modules whose data is actually present locally: bundled (sqlite
        # shipped in the wheel) or remote packs already cached under
        # ``~/.cache/resolvekit/``. Remote modules the user hasn't
        # explicitly opted into are silently skipped — per v1-scope §225,
        # auto() never triggers a network fetch. Modules that load only on
        # request are skipped too.
        requested = [
            module_id
            for module_id in available
            if module_id not in ON_REQUEST_MODULE_IDS
            and _module_data_locally_available(
                module_id, available[module_id], manifest_overrides
            )
        ]
        if not requested:
            raise NoModulesInstalledError()
    else:
        assert module_ids is not None
        requested = list(dict.fromkeys(module_ids))

    resolved: dict[str, Path] = {}
    queue = deque(requested)
    while queue:
        module_id = queue.popleft()
        if module_id in resolved:
            continue
        if module_id not in available:
            raise DataModuleNotFoundError(module_id, searched=sorted(available))
        path = available[module_id]
        resolved[module_id] = path

        metadata = load_module_metadata(module_id, path, overrides=manifest_overrides)
        # ``module_dependencies`` are advisory cross-reference links, not load
        # requirements. Expand them only in auto() mode, where the load set is
        # "everything locally available" anyway (silently skipping remote packs
        # the user hasn't downloaded — see v1-scope §225). Explicit ``module_ids``
        # are AUTHORITATIVE: the load set is exactly what the caller named (plus
        # overlay bases, which are structural), independent of cache or on-disk
        # state — so resolution is identical on a dev box with extra packs
        # downloaded and on a lean deployment that bakes only the named modules.
        if auto_mode:
            for dependency in metadata.module_dependencies:
                if dependency in resolved:
                    continue
                if dependency not in available or not _module_data_locally_available(
                    dependency, available[dependency], manifest_overrides
                ):
                    continue
                queue.append(dependency)
        if metadata.is_overlay:
            for dependency in metadata.base_module_ids or []:
                if dependency in resolved:
                    continue
                if auto_mode and (
                    dependency not in available
                    or not _module_data_locally_available(
                        dependency, available[dependency], manifest_overrides
                    )
                ):
                    continue
                queue.append(dependency)

    # Keep the bundled precedence, then use a stable order for third-party
    # packs, in auto and explicit mode alike. Registration and entry-point
    # enumeration can vary across hosts.
    from resolvekit.core.module_registry import get_canonical_manifest_paths

    manifest = get_canonical_manifest_paths()
    ordered = [key for key in manifest if key in resolved]
    ordered.extend(sorted(resolved.keys() - manifest.keys()))
    return {key: resolved[key] for key in ordered}
