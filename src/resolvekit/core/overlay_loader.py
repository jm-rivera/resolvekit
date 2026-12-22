"""Loader for datapacks with overlay support and base module tracking."""

import logging
import re
import sqlite3
from collections import defaultdict
from collections.abc import Mapping, Sequence
from contextlib import closing
from functools import cached_property
from itertools import batched
from pathlib import Path

from resolvekit.core.datapack import (
    ByodOverlayMetadata,
    DataPackLoader,
    DataPackMetadata,
    LoadedDataPack,
    PackContent,
)
from resolvekit.core.errors import (
    IncompatibleFeatureSchemaError,
    IncompatibleVersionError,
    MissingModuleDependencyError,
    OverlayConstraintError,
)
from resolvekit.core.sqlite_snapshot import SQLiteSnapshot
from resolvekit.core.version import check_version_compatibility

logger = logging.getLogger(__name__)


class LoadedOverlayPack(LoadedDataPack):
    """A loaded datapack that may reference other datapacks as base modules."""

    def __init__(
        self,
        metadata: DataPackMetadata,
        base_path: Path,
        base_modules: dict[str, LoadedDataPack] | None = None,
        *,
        _source: LoadedDataPack | None = None,
    ):
        super().__init__(metadata, base_path)
        self._source = _source
        self._base_modules = dict(base_modules or {})

    @cached_property
    def sqlite_snapshot(self) -> SQLiteSnapshot:
        if self._source is not None:
            return self._source.sqlite_snapshot
        return super().sqlite_snapshot

    def assert_unchanged(self) -> None:
        if self._source is not None:
            self._source.assert_unchanged()
        else:
            super().assert_unchanged()

    @property
    def base_modules(self) -> dict[str, LoadedDataPack]:
        """Return the base module mapping for overlays."""
        return dict(self._base_modules)


class OverlayLoader:
    """Loads datapacks and enforces overlay→base module version constraints."""

    def __init__(self, validate_checksums: bool = True):
        """Initialize the loader.

        Args:
            validate_checksums: Whether to validate artifact checksums
        """
        self._base_loader = DataPackLoader(validate_checksums=validate_checksums)

    def load(
        self,
        path: Path | str,
        base_modules: dict[str, LoadedDataPack] | None = None,
        *,
        prior_overlays: Sequence[LoadedDataPack] = (),
    ) -> LoadedOverlayPack:
        """Load a datapack from a directory.

        Args:
            path: Path to datapack directory
            base_modules: Dict mapping module IDs to loaded base modules
            prior_overlays: Previously supplied overlays in composition order

        Returns:
            LoadedOverlayPack instance

        Raises:
            FileNotFoundError: If directory or required files missing
            MissingModuleDependencyError: If overlay's base modules are missing
            IncompatibleVersionError: If major version mismatch with base
            ValueError: If metadata invalid
        """
        loaded = self._base_loader.load(path)
        resolved: dict[str, LoadedDataPack] = {}
        if loaded.metadata.is_overlay:
            resolved = self.validate_stack(
                base_modules or {}, [*prior_overlays, loaded]
            )[loaded.module_id]
        return LoadedOverlayPack(
            metadata=loaded.metadata,
            base_path=loaded.base_path,
            base_modules=resolved,
            _source=loaded,
        )

    def validate_stack(
        self,
        base_modules: Mapping[str, LoadedDataPack],
        overlays: Sequence[LoadedDataPack],
        *,
        _verified_prefix: Sequence[LoadedDataPack] = (),
    ) -> dict[str, dict[str, LoadedDataPack]]:
        """Validate layers in store order, reusing an internal, checked prefix."""
        if any(overlay.metadata.byod is not None for overlay in overlays):
            for module_id, pack in base_modules.items():
                if module_id != pack.module_id or pack.metadata.is_overlay:
                    raise OverlayConstraintError(
                        f"Invalid base module mapping for {module_id!r}"
                    )
        seen = set(base_modules)
        bases_by_domain: dict[str, list[LoadedDataPack]] = defaultdict(list)
        for pack in base_modules.values():
            bases_by_domain[pack.pack_id].append(pack)

        resolved: dict[str, dict[str, LoadedDataPack]] = {}
        prior: dict[str, list[LoadedDataPack]] = defaultdict(list)
        visible_packs = list(base_modules.values())
        claimed: set[str] = set()
        for pack in _verified_prefix:
            pack.assert_unchanged()
            seen.add(pack.module_id)
            prior[pack.pack_id].append(pack)
            if pack.metadata.byod is not None:
                claimed.update(pack.metadata.byod.created_ids)
            if pack.metadata.allow_new_entities and bases_by_domain[pack.pack_id]:
                visible_packs.append(pack)
        for overlay in overlays:
            metadata = overlay.metadata
            module_id = overlay.module_id
            if module_id in seen:
                raise OverlayConstraintError(
                    f"Duplicate datapack module ID {module_id!r}"
                )
            seen.add(module_id)
            if not metadata.is_overlay:
                raise OverlayConstraintError(
                    f"Expected an overlay for module {module_id!r}"
                )
            resolved[module_id] = self._resolve_base_modules(metadata, base_modules)
            domain = overlay.pack_id
            if metadata.byod is not None:
                _validate_verified(
                    overlay,
                    metadata.byod,
                    bases_by_domain[domain],
                    prior[domain],
                    visible_packs,
                )
                claimed.update(metadata.byod.created_ids)
            elif metadata.allow_new_entities and bases_by_domain[domain]:
                if collisions := _existing_ids(claimed, [overlay]):
                    raise OverlayConstraintError(
                        f"Overlay {module_id!r} contains a verified mint "
                        f"{min(collisions)!r}. Rebuild it on the intended prefix "
                        "as a verified enrichment."
                    )
            if is_legacy_byod(metadata):
                logger.warning(
                    "Unverified legacy BYOD overlay %s. Rebuild from its original "
                    "rows and verified inputs to record its ancestry.",
                    module_id,
                )
            prior[domain].append(overlay)
            if metadata.allow_new_entities and bases_by_domain[domain]:
                visible_packs.append(overlay)
        return resolved

    def _resolve_base_modules(
        self, metadata: DataPackMetadata, base_modules: Mapping[str, LoadedDataPack]
    ) -> dict[str, LoadedDataPack]:
        required_base_module_ids = metadata.base_module_ids or []
        missing = [
            module_id
            for module_id in required_base_module_ids
            if module_id not in base_modules
        ]
        if missing:
            raise MissingModuleDependencyError(metadata.module_id, missing)

        resolved_base_modules = {
            module_id: base_modules[module_id] for module_id in required_base_module_ids
        }
        for base_module in resolved_base_modules.values():
            self._check_version_compatibility(
                base_version=base_module.metadata.entity_schema_version,
                overlay_version=metadata.entity_schema_version,
                overlay_id=metadata.datapack_id,
            )
            self._check_feature_schema_compatibility(
                expected_version=base_module.metadata.feature_schema_version,
                actual_version=metadata.feature_schema_version,
                pack_id=metadata.domain_pack_id,
            )

        return resolved_base_modules

    def _check_version_compatibility(
        self,
        base_version: str,
        overlay_version: str,
        overlay_id: str,
    ) -> None:
        """Check version compatibility between base and overlay.

        Args:
            base_version: Base pack entity schema version
            overlay_version: Overlay pack entity schema version
            overlay_id: Overlay pack ID (for error messages)

        Raises:
            IncompatibleVersionError: If major version mismatch
        """
        check = check_version_compatibility(base_version, overlay_version)

        if not check.compatible:
            raise IncompatibleVersionError(
                base_version=base_version,
                overlay_version=overlay_version,
                field="entity_schema_version",
            )

        if check.warning:
            logger.warning(
                "Version mismatch for %s: %s (base: %s, overlay: %s)",
                overlay_id,
                check.warning,
                base_version,
                overlay_version,
            )

    def _check_feature_schema_compatibility(
        self,
        expected_version: str,
        actual_version: str,
        pack_id: str,
    ) -> None:
        """Require exact feature schema matches for overlays."""
        if expected_version == actual_version:
            return
        raise IncompatibleFeatureSchemaError(
            pack_id=pack_id,
            datapack_version=actual_version,
            extractor_version=expected_version,
        )


def is_legacy_byod(metadata: DataPackMetadata) -> bool:
    """Identify overlays from the original BYOD writer by its metadata convention."""
    # Old builds used the namespace as their only source and repeated the
    # generated artifact ID as the module ID.
    if (
        metadata.pack_type != "overlay"
        or metadata.module_id != metadata.datapack_id
        or len(metadata.source_datasets) != 1
    ):
        return False
    namespace = re.escape(metadata.source_datasets[0])
    return (
        re.fullmatch(rf"{namespace}-byod-[0-9a-f]{{12}}", metadata.module_id)
        is not None
    )


def _by_module_id(content: PackContent) -> str:
    return content.module_id


def _validate_verified(
    overlay: LoadedDataPack,
    metadata: ByodOverlayMetadata,
    bases: Sequence[LoadedDataPack],
    prior: Sequence[LoadedDataPack],
    visible_packs: Sequence[LoadedDataPack],
) -> None:
    module_id = overlay.module_id
    # Base order carries no precedence, so the same set matches in any order.
    if sorted(metadata.base, key=_by_module_id) != sorted(
        (pack.content for pack in bases), key=_by_module_id
    ):
        raise OverlayConstraintError(
            f"Overlay {module_id!r} does not match its recorded base modules."
        )
    if metadata.parents and metadata.parents != tuple(pack.content for pack in prior):
        raise OverlayConstraintError(
            f"Overlay {module_id!r} does not match the complete ordered parent prefix. "
            "Rebuild it on the intended prefix."
        )

    created = set(metadata.created_ids)
    rows = _verified_entity_ids(overlay, created)
    if missing := created - rows:
        raise OverlayConstraintError(
            f"Overlay {module_id!r} claims {min(missing)!r} without an entity row."
        )
    if collisions := _existing_ids(created, visible_packs):
        raise OverlayConstraintError(
            f"Overlay {module_id!r} claims existing entity {min(collisions)!r}. "
            "Choose a distinct ID or rebuild it as a verified enrichment."
        )

    unobserved = rows - created
    unobserved -= _existing_ids(unobserved, bases)
    # Restricted generic overlays can enrich only original base entities. They
    # cannot contribute new IDs to either the recorded prefix or the live stack.
    if metadata.parents:
        prior_sources = [pack for pack in prior if pack.metadata.allow_new_entities]
        unobserved -= _existing_ids(unobserved, prior_sources)
    if unobserved:
        raise OverlayConstraintError(
            f"Overlay {module_id!r} enriches {min(unobserved)!r} outside its "
            "declared base and parent prefix."
        )
    # Even a layer with no writes must verify that the content comparisons
    # above still describe the input snapshots.
    for pack in (*bases, *prior, overlay):
        pack.assert_unchanged()


def _verified_entity_ids(pack: LoadedDataPack, created: set[str]) -> set[str]:
    pack.assert_unchanged()
    try:
        with closing(sqlite3.connect(pack.sqlite_snapshot.uri, uri=True)) as conn:
            for table in ("names", "codes", "relations"):
                row = conn.execute(
                    f"SELECT owned.entity_id FROM {table} AS owned "
                    "WHERE NOT EXISTS (SELECT 1 FROM entities "
                    "WHERE entities.entity_id = owned.entity_id) LIMIT 1"
                ).fetchone()
                if row is not None:
                    raise OverlayConstraintError(
                        f"Overlay {pack.module_id!r} has a {table} row for "
                        f"{row[0]!r} without an entity row."
                    )
            for (entity_id,) in conn.execute(
                "SELECT entity_id FROM names WHERE name_kind = 'canonical'"
            ):
                if entity_id not in created:
                    raise OverlayConstraintError(
                        f"Overlay {pack.module_id!r} gives enriched entity "
                        f"{entity_id!r} a canonical name row."
                    )

            entity_ids: set[str] = set()
            for (entity_id,) in conn.execute("SELECT entity_id FROM entities"):
                if not isinstance(entity_id, str) or not entity_id:
                    raise OverlayConstraintError(
                        f"Overlay {pack.module_id!r} contains invalid entity ID {entity_id!r}."
                    )
                if entity_id in entity_ids:
                    raise OverlayConstraintError(
                        f"Overlay {pack.module_id!r} contains duplicate entity ID {entity_id!r}."
                    )
                entity_ids.add(entity_id)
            return entity_ids
    except sqlite3.DatabaseError as exc:
        raise OverlayConstraintError(
            f"Overlay {pack.module_id!r} has an invalid SQLite catalogue: {exc}"
        ) from exc


def _existing_ids(candidates: set[str], packs: Sequence[LoadedDataPack]) -> set[str]:
    remaining = set(candidates)
    for pack in packs:
        if not remaining:
            break
        pack.assert_unchanged()
        with closing(sqlite3.connect(pack.sqlite_snapshot.uri, uri=True)) as conn:
            for batch in batched(tuple(remaining), 900):
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    f"SELECT entity_id FROM entities WHERE entity_id IN ({placeholders})",
                    batch,
                )
                remaining.difference_update(row[0] for row in rows)
        pack.assert_unchanged()
    return candidates - remaining
