"""Open datapack stores and compose overlays for resolver construction."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field

from resolvekit.core.datapack import LoadedDataPack
from resolvekit.core.linking import BaseNormalizer, Normalizer
from resolvekit.core.registry import DomainPack
from resolvekit.core.store import (
    EntityStore,
    SQLiteEntityStore,
    compose_base_module_store,
)
from resolvekit.core.store.merging import MergingCompositeStore, OverlayPolicy
from resolvekit.core.store.sqlite import SQLiteTuning


@dataclass(frozen=True, slots=True)
class _DomainStores:
    bases: tuple[LoadedDataPack, ...]
    base_store: EntityStore
    cleanup: ExitStack
    overlays: list[tuple[EntityStore, OverlayPolicy]] = field(default_factory=list)


def _build_domain_stores(
    base_packs: dict[str, LoadedDataPack],
    overlay_packs: dict[str, LoadedDataPack],
    pack_filter: set[str],
    *,
    cleanup: ExitStack,
    sqlite_tuning: SQLiteTuning | None = None,
) -> dict[str, _DomainStores]:
    """Open all base stores before opening any overlay, with per-domain cleanup."""
    bases_by_domain: dict[str, list[LoadedDataPack]] = {}
    for loaded in base_packs.values():
        pack_id = loaded.pack_id
        if not pack_filter or pack_id in pack_filter:
            bases_by_domain.setdefault(pack_id, []).append(loaded)

    domains: dict[str, _DomainStores] = {}
    for pack_id, loaded_list in bases_by_domain.items():
        domain_cleanup = cleanup.enter_context(ExitStack())
        base = compose_base_module_store(
            domain=pack_id, loaded_packs=loaded_list, sqlite_tuning=sqlite_tuning
        )
        domain_cleanup.callback(base.close)
        domains[pack_id] = _DomainStores(tuple(loaded_list), base, domain_cleanup)

    for loaded in overlay_packs.values():
        domain = domains.get(loaded.pack_id)
        if domain is None:
            continue
        loaded.assert_unchanged()
        overlay = SQLiteEntityStore(
            loaded.db_path, tuning=sqlite_tuning, snapshot=loaded.sqlite_snapshot
        )
        domain.cleanup.callback(overlay.close)
        policy = OverlayPolicy(
            allow_new_entities=loaded.metadata.allow_new_entities,
            preserve_canonical_name=loaded.metadata.byod is not None,
        )
        domain.overlays.append((overlay, policy))

    return domains


def _build_final_stores(
    domains: dict[str, _DomainStores],
    available_packs: dict[str, DomainPack],
    pack_normalizers_for_merge: dict[str, Normalizer],
) -> dict[str, EntityStore]:
    """Build the final stores for the domains with registered factories."""
    stores: dict[str, EntityStore] = {}
    for pack_id in available_packs:
        domain = domains[pack_id]
        if not domain.overlays:
            stores[pack_id] = domain.base_store
            continue

        normalizer = pack_normalizers_for_merge.get(pack_id)
        stores[pack_id] = MergingCompositeStore(
            [domain.base_store, *(store for store, _ in domain.overlays)],
            normalizer if normalizer is not None else BaseNormalizer(),
            [None, *(policy for _, policy in domain.overlays)],
        )

    return stores
