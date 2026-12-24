"""Open datapack stores and compose overlays for resolver construction."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field

from resolvekit.core.datapack import LoadedDataPack
from resolvekit.core.linking import BaseNormalizer, Normalizer
from resolvekit.core.module_registry import get_canonical_manifest_paths
from resolvekit.core.registry import DomainPack
from resolvekit.core.store import (
    EntityStore,
    SQLiteEntityStore,
    compose_base_module_store,
)
from resolvekit.core.store.merging import (
    MergingCompositeStore,
    OverlayPolicy,
    visible_code_systems,
)
from resolvekit.core.store.sqlite import SQLiteTuning


@dataclass(frozen=True, slots=True)
class _DomainStores:
    bases: tuple[LoadedDataPack, ...]
    base_store: SQLiteEntityStore
    cleanup: ExitStack
    overlays: list[tuple[SQLiteEntityStore, OverlayPolicy]] = field(
        default_factory=list
    )

    @property
    def readers(self) -> tuple[SQLiteEntityStore, ...]:
        return (self.base_store, *(store for store, _ in self.overlays))

    @property
    def overlay_policies(self) -> list[OverlayPolicy | None]:
        return [None, *(policy for _, policy in self.overlays)]

    def code_systems(self) -> frozenset[str]:
        return visible_code_systems(self.readers, self.overlay_policies)

    def append_overlay(
        self, loaded: LoadedDataPack, sqlite_tuning: SQLiteTuning | None
    ) -> None:
        loaded.assert_unchanged()
        overlay = SQLiteEntityStore(
            loaded.db_path, tuning=sqlite_tuning, snapshot=loaded.sqlite_snapshot
        )
        self.cleanup.callback(overlay.close)
        policy = OverlayPolicy(
            allow_new_entities=loaded.metadata.allow_new_entities,
            preserve_canonical_name=loaded.metadata.byod is not None,
        )
        self.overlays.append((overlay, policy))

    def merged(self, normalizer: Normalizer | None) -> EntityStore:
        """Borrow the catalogue visible through the most recently attached overlay."""
        if not self.overlays:
            return self.base_store
        return MergingCompositeStore(
            [*self.readers],
            normalizer if normalizer is not None else BaseNormalizer(),
            self.overlay_policies,
        )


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
        _mark_shipped_rows(base, pack_id, loaded_list, sqlite_tuning=sqlite_tuning)
        domains[pack_id] = _DomainStores(tuple(loaded_list), base, domain_cleanup)

    for loaded in overlay_packs.values():
        domain = domains.get(loaded.pack_id)
        if domain is None:
            continue
        domain.append_overlay(loaded, sqlite_tuning)

    return domains


def _is_shipped(loaded: LoadedDataPack) -> bool:
    """Return whether *loaded* is one of resolvekit's own bundled or remote modules.

    A bundled module loads from the manifest's location for its module ID. A
    remote module's data sits in the download cache, so it counts when the
    manifest lists its module ID and its metadata declares the remote
    distribution that pins the artifacts' checksums. Everything else (BYOD
    and ``from_records`` packs, third-party modules, copies of shipped packs
    at other paths) is user data.
    """
    canonical = get_canonical_manifest_paths().get(loaded.module_id)
    if canonical is None:
        return False
    if loaded.metadata.distribution == "remote":
        return True
    try:
        return (
            canonical == loaded.base_path
            or canonical.resolve() == loaded.base_path.resolve()
        )
    except (OSError, RuntimeError):
        return False


def _mark_shipped_rows(
    store: SQLiteEntityStore,
    domain: str,
    loaded_packs: list[LoadedDataPack],
    *,
    sqlite_tuning: SQLiteTuning | None,
) -> None:
    """Tell a composed base store which of its rows are shipped data.

    When shipped and user modules share a domain they compose into one store,
    so the user modules also get a store of their own that answers the user
    data lookups exactly.
    """
    user_packs = [loaded for loaded in loaded_packs if not _is_shipped(loaded)]
    if len(user_packs) == len(loaded_packs):
        return
    store.mark_shipped(
        user_rows=compose_base_module_store(
            domain=domain, loaded_packs=user_packs, sqlite_tuning=sqlite_tuning
        )
        if user_packs
        else None
    )


def _build_final_stores(
    domains: dict[str, _DomainStores],
    available_packs: dict[str, DomainPack],
    pack_normalizers_for_merge: dict[str, Normalizer],
) -> dict[str, EntityStore]:
    """Build the final stores for the domains with registered factories."""
    return {
        pack_id: domains[pack_id].merged(pack_normalizers_for_merge.get(pack_id))
        for pack_id in available_packs
    }
