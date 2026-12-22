"""Router construction and resolver assembly.

This is the top-level module in the loading subpackage — it imports from its
siblings (pack_loader, store_builder, module_catalog) and orchestrates the
full construction sequence.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from typing import TYPE_CHECKING, Any, Literal

from resolvekit.capabilities import Capability, DefaultMatching
from resolvekit.capabilities._compiler import compile_capabilities, freeze_capabilities
from resolvekit.core.engine import (
    AutoRouter,
    ExplicitRouter,
    HybridRouter,
    MultiPackRunner,
    RoutingMode,
)
from resolvekit.core.explain import MemoryTraceSink, NullTraceSink, TraceSink
from resolvekit.core.util.normalization import TextNormalizer

if TYPE_CHECKING:
    from pathlib import Path

    from resolvekit.core.api.loading.store_builder import _DomainStores
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.catalogue.inputs import ArtifactUse
    from resolvekit.core.datapack import LoadedDataPack
    from resolvekit.core.store.sqlite import SQLiteTuning
    from resolvekit.core.util.sentinel import SentinelBlocklist

logger = logging.getLogger(__name__)


def _build_router(
    mode: RoutingMode,
    available_packs: list[str],
    pack_hints: dict[str, Any] | None = None,
) -> ExplicitRouter | AutoRouter | HybridRouter:
    """Build router based on routing mode."""
    if mode == RoutingMode.EXPLICIT:
        return ExplicitRouter(available_packs=available_packs)
    elif mode == RoutingMode.HYBRID:
        return HybridRouter(packs=available_packs)
    else:
        return AutoRouter(available_packs=available_packs, pack_hints=pack_hints)


def _build_resolver_from_paths(
    *,
    cls: type[Resolver],
    datapack_paths: list[str | Path],
    packs: list[str] | None,
    routing_mode: RoutingMode,
    trace: bool | TraceSink,
    normalizer: TextNormalizer | None,
    max_query_length: int,
    cache_size: int = 1024,
    sqlite_tuning: SQLiteTuning | None = None,
    default_timeout: float | None = None,
    capabilities: Sequence[Capability] = (DefaultMatching(),),
    confidence_threshold: float | None = None,
    sentinel_blocklist: SentinelBlocklist | None = None,
    default_to: str | list[str] | None = None,
    on_missing: Literal["raise", "null", "auto"] = "auto",
    warm: bool = True,
    prepare_overlays: Callable[
        [dict[str, _DomainStores], dict[str, LoadedDataPack]], None
    ]
    | None = None,
) -> Resolver:
    from resolvekit.core.api.loading.module_catalog import (
        _ensure_remote_data_available,
        _load_and_separate_datapacks,
        _validate_module_dependencies,
        _validate_overlay_relationships,
    )
    from resolvekit.core.api.loading.pack_loader import (
        _create_pack_instances,
        _domain_availability,
        _factories,
    )
    from resolvekit.core.api.loading.store_builder import (
        _build_domain_stores,
        _build_final_stores,
    )
    from resolvekit.core.registry import _ensure_builtin_factories

    _ensure_builtin_factories()
    pack_filter = set(packs or [])

    _ensure_remote_data_available(datapack_paths, pack_filter)

    base_packs, overlay_packs = _load_and_separate_datapacks(
        datapack_paths, pack_filter
    )
    _validate_module_dependencies(base_packs, overlay_packs, pack_filter)
    _validate_overlay_relationships(overlay_packs, base_packs, pack_filter)

    with ExitStack() as cleanup:
        domains = _build_domain_stores(
            base_packs,
            overlay_packs,
            pack_filter,
            cleanup=cleanup,
            sqlite_tuning=sqlite_tuning,
        )
        factories = _factories(domains)
        if prepare_overlays is not None:
            prepare_overlays({key: domains[key] for key in factories}, overlay_packs)
        selection = freeze_capabilities(capabilities)
        compiled = compile_capabilities(
            selection,
            _domain_availability(domains, factories),
            legacy_threshold=confidence_threshold,
        )
        artifacts: list[ArtifactUse] = []
        source_cleanup = (
            cleanup.enter_context(ExitStack())
            if any(plan.sources for plan in compiled.plans.values())
            else None
        )
        available_packs, pack_profiles, pack_normalizers_for_merge = (
            _create_pack_instances(
                domains,
                factories=factories,
                compiled=compiled,
                # Resolver applies confidence_threshold= itself, and warns
                # when no pack accepts it.
                apply_threshold=confidence_threshold is None,
                artifacts=artifacts,
                source_cleanup=source_cleanup,
            )
        )

        if not available_packs:
            raise ValueError(
                f"No valid packs found in datapacks. "
                f"Filter: {pack_filter or 'none'}, paths: {datapack_paths}"
            )

        for pack_id in domains.keys() - available_packs.keys():
            domains[pack_id].cleanup.close()

        stores = _build_final_stores(
            domains, available_packs, pack_normalizers_for_merge
        )

        pack_hints = {}
        for pack_id, pack in available_packs.items():
            if pack.routing_hints is not None:
                pack_hints[pack_id] = pack.routing_hints

        router = _build_router(
            routing_mode, list(available_packs.keys()), pack_hints=pack_hints
        )
        if isinstance(trace, TraceSink):
            trace_sink: TraceSink = trace
        elif trace:
            trace_sink = MemoryTraceSink()
        else:
            trace_sink = NullTraceSink()
        pack_normalizers = {
            pack_id: TextNormalizer(profile)
            for pack_id, profile in pack_profiles.items()
        }

        runner = MultiPackRunner(
            router=router,
            packs=available_packs,
            stores=stores,
            source_cleanup=source_cleanup,
            trace_sink=trace_sink,
            pack_normalizers=pack_normalizers,
            pack_code_normalizers=pack_normalizers_for_merge,
        )

        loaded_modules = {
            pack_id: list(domains[pack_id].bases) for pack_id in available_packs
        }

        # Capture the loaded overlay packs so the Resolver can carry them forward
        # into chained augment() calls.
        loaded_overlays = [
            pack for pack in overlay_packs.values() if pack.pack_id in available_packs
        ]

        resolver = cls(
            runner=runner,
            normalizer=normalizer,
            pack_profiles=pack_profiles,
            max_query_length=max_query_length,
            routing_mode=routing_mode,
            loaded_modules=loaded_modules,
            loaded_overlays=loaded_overlays,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            confidence_threshold=confidence_threshold,
            sentinel_blocklist=sentinel_blocklist,
            default_to=default_to,
            on_missing=on_missing,
            warm=warm,
        )
        resolver._pack_types = {
            key: type(pack) for key, pack in available_packs.items()
        }
        resolver._artifact_uses = tuple(artifacts)
        resolver._compiled = compiled
        resolver._capabilities = selection
        resolver._profile = compiled.profile_for(available_packs)
        resolver._trace_option = trace
        resolver._readers = tuple(
            reader for pack_id in available_packs for reader in domains[pack_id].readers
        )
        # The runner now owns the final stores, including the children of composites.
        cleanup.pop_all()
        return resolver
