"""The catalog of installed modules."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from resolvekit._core import module_registry
from resolvekit._core.remote import cached_module_path

__all__ = ["ModuleInfo", "modules"]


class ModuleInfo(BaseModel):
    """Catalog metadata for one installed module.

    Returned by :func:`resolvekit.modules`. Includes both identity metadata
    and cache state so callers need not call a separate ``cache_status()``
    function.
    """

    model_config = ConfigDict(frozen=True)

    module_id: str
    domain: str
    entity_types: tuple[str, ...]
    distribution: Literal["bundled", "remote"]
    size_mb: float | None = Field(
        default=None,
        description=(
            "Uncompressed on-disk size in MB; None when the module "
            "is remote and not yet downloaded."
        ),
    )
    download_size_mb: float | None = Field(
        default=None,
        description=(
            "Compressed wire size in MB for remote modules; None for bundled modules."
        ),
    )
    is_available: bool = Field(
        description=(
            "True when the module's data is usable now without "
            "triggering a download (always True for bundled "
            "modules; True for remote modules whose data is on "
            "disk). The default resolver loads bundled modules only; "
            "name a remote one in Resolver.from_modules()."
        ),
    )
    remote_url: str | None
    data_version: str | None = Field(
        default=None,
        description=(
            "Per-module CalVer (e.g. '2026.04'). Differs from "
            "Resolver.info()['data_version'], which aggregates "
            "across all loaded modules into a single string."
        ),
    )
    cache_path: Path | None = Field(
        default=None,
        description=(
            "On-disk cache path for remote modules when the data is "
            "present locally; None for bundled modules or uncached remote modules."
        ),
    )


def modules() -> list[ModuleInfo]:
    """List every module installed in this resolvekit installation.

    Returns the full catalog: bundled modules (always available) plus
    remote modules (``is_available=True`` only when their data is on
    disk). Reads the manifest and the on-disk cache, without network access.
    The default resolver leaves out remote modules, available or not.

    Returns:
        List of :class:`ModuleInfo`, sorted by ``module_id``.
    """
    overrides = module_registry.get_manifest_overrides()
    result: list[ModuleInfo] = []

    for module_id, path, raw_entry in module_registry.iter_manifest_entries():
        metadata = module_registry.load_module_metadata(
            module_id, path, overrides=overrides
        )
        if metadata.distribution == "bundled":
            is_available = True
            cache_path: Path | None = None
        else:
            cache_path = cached_module_path(metadata)
            is_available = cache_path is not None

        result.append(
            ModuleInfo(
                module_id=metadata.module_id,
                domain=metadata.domain_pack_id,
                entity_types=tuple(raw_entry.get("entity_types", ())),
                distribution=metadata.distribution,
                size_mb=raw_entry.get("size_mb"),
                download_size_mb=metadata.download_size_mb,
                is_available=is_available,
                remote_url=metadata.remote_url,
                data_version=metadata.data_version,
                cache_path=cache_path,
            )
        )

    return sorted(result, key=lambda m: m.module_id)
