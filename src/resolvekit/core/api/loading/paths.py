"""Router construction and resolver assembly.

This is the top-level module in the loading subpackage — it imports from its
siblings (pack_loader, store_builder, module_catalog) and orchestrates the
full construction sequence.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from contextlib import ExitStack
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

from resolvekit.capabilities import Capability, DefaultMatching
from resolvekit.capabilities._compiler import compile_capabilities, freeze_capabilities
from resolvekit.core.api.loading.store_builder import is_shipped
from resolvekit.core.catalogue.options import OpenOptions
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


def _user_publisher(pack_id: str, loaded_packs: Iterable[LoadedDataPack]) -> str:
    """Name the module that holds the user's data in a pack, if there is one."""
    modules = {
        loaded.module_id
        for loaded in loaded_packs
        if loaded.pack_id == pack_id and not is_shipped(loaded)
    }
    return modules.pop() if len(modules) == 1 else pack_id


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
    capabilities: Sequence[Capability] | None = None,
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
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.engine.decision import ThresholdDecisionPolicy
    from resolvekit.core.registry import _ensure_builtin_factories

    options = OpenOptions(
        routing_mode=routing_mode,
        trace=trace,
        normalizer=normalizer,
        max_query_length=max_query_length,
        cache_size=cache_size,
        sqlite_tuning=sqlite_tuning,
        default_timeout=default_timeout,
        sentinel_blocklist=sentinel_blocklist,
        default_to=tuple(default_to) if isinstance(default_to, list) else default_to,
        on_missing=on_missing,
        warm=warm,
        capabilities=freeze_capabilities(capabilities)
        if capabilities is not None
        else None,
        confidence_threshold=confidence_threshold,
    )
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
            sqlite_tuning=options.sqlite_tuning,
        )
        factories = _factories(domains)
        if prepare_overlays is not None:
            prepare_overlays({key: domains[key] for key in factories}, overlay_packs)
        compiled = compile_capabilities(
            options.capabilities
            if options.capabilities is not None
            else (DefaultMatching(),),
            _domain_availability(domains, factories),
            legacy_threshold=options.confidence_threshold,
        )
        artifacts: list[ArtifactUse] = []
        available_packs, pack_profiles, pack_normalizers_for_merge = (
            _create_pack_instances(
                domains,
                factories=factories,
                compiled=compiled,
                # confidence_threshold= is applied separately, with a warning
                # when no pack accepts it.
                apply_threshold=confidence_threshold is None,
                artifacts=artifacts,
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
            options.routing_mode, list(available_packs.keys()), pack_hints=pack_hints
        )
        if isinstance(options.trace, TraceSink):
            trace_sink: TraceSink = options.trace
        elif options.trace:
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
            trace_sink=trace_sink,
            pack_normalizers=pack_normalizers,
            pack_code_normalizers=pack_normalizers_for_merge,
            use_prepared_normalization=normalizer is not None,
            group_publishers={
                pack_id: _user_publisher(
                    pack_id, (*domains[pack_id].bases, *overlay_packs.values())
                )
                for pack_id in available_packs
            },
        )

        standard_init = cls.__init__ is Resolver.__init__
        if options.confidence_threshold is not None and standard_init:
            # Built-ins receive the threshold through DomainPlan. Opaque packs
            # get a best-effort override of the policy bound to their runner.
            opaque = frozenset(
                domain for domain, plan in compiled.plans.items() if plan.opaque_default
            )
            applied = runner.apply_confidence_threshold(
                threshold=options.confidence_threshold, pack_ids=opaque
            )
            if not applied and not any(
                domain not in opaque and isinstance(policy, ThresholdDecisionPolicy)
                for domain, policy in runner._decision_policies().items()
            ):
                logger.warning(
                    "confidence_threshold=%.4f was passed but no ThresholdDecisionPolicy "
                    "was found on any runner — the override had no effect. "
                    "Check that the resolver was built with a compatible runner type.",
                    options.confidence_threshold,
                )

        loaded_modules = {
            pack_id: list(domains[pack_id].bases) for pack_id in available_packs
        }

        # Capture the loaded overlay packs so the Resolver can carry them forward
        # into chained augment() calls.
        loaded_overlays = [
            pack for pack in overlay_packs.values() if pack.pack_id in available_packs
        ]

        target = options.default_to
        resolver = cls(
            runner=runner,
            normalizer=options.normalizer,
            pack_profiles=pack_profiles,
            max_query_length=options.max_query_length,
            routing_mode=options.routing_mode,
            loaded_modules=loaded_modules,
            loaded_overlays=loaded_overlays,
            cache_size=options.cache_size,
            sqlite_tuning=options.sqlite_tuning,
            default_timeout=options.default_timeout,
            # Preserve the arguments received by customised constructors.
            confidence_threshold=None
            if standard_init
            else options.confidence_threshold,
            sentinel_blocklist=options.sentinel_blocklist,
            default_to=list(target) if isinstance(target, tuple) else target,
            on_missing=options.on_missing,
            warm=options.warm,
        )
        resolver._pack_types = {
            key: type(pack) for key, pack in available_packs.items()
        }
        resolver._artifact_uses = tuple(artifacts)
        resolver._compiled = compiled
        if compiled.matchers:
            resolver._use_matchers(compiled.matchers, runner)
        resolver._profile = compiled.profile_for(
            available_packs,
            settings=resolver._profile_settings(),
            decision_policies=runner._decision_policies(),
        )
        resolver._warn_unknown_types(
            {kind for _, kind in resolver._preferred_types}, "PreferTypes"
        )
        # Keep constructor customisation of runtime settings while preserving
        # the matching, tracing and legacy choices bound by this loader.
        resolver._options = replace(
            resolver._options,
            trace=options.trace,
            capabilities=options.capabilities,
            confidence_threshold=options.confidence_threshold
            if standard_init
            else resolver._options.confidence_threshold,
        )
        resolver._readers = tuple(
            reader for pack_id in available_packs for reader in domains[pack_id].readers
        )
        # The runner now owns the final stores, including the children of composites.
        cleanup.pop_all()
        return resolver
