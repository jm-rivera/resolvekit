"""Discover-stage helpers for domain entity-ID collection."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from resolvekit.builder.geo_shared import GeoSharedStore
from resolvekit.builder.pipeline.build_report import write_build_report
from resolvekit.builder.pipeline.geo_staging import (
    _compute_geo_seed_frontier,
    _geo_coverage_status,
    _set_geo_coverage_meta,
)
from resolvekit.builder.sources.discovery_events import (
    BatchComplete,
    DiscoverProgress,
    DiscoveryProgressEvent,
    DomainComplete,
    DomainProgress,
    DomainStart,
    UnitBatch,
    UnitComplete,
    UnitProgress,
    UnitStart,
)
from resolvekit.builder.sources.protocol import (
    FilteredDiscoveryAdapter,
    IncrementalFilteredDiscoveryAdapter,
)
from resolvekit.builder.utils import chunk_list

if TYPE_CHECKING:
    from resolvekit.builder.pipeline.core import BuildContext

from resolvekit.builder.pipeline.types import BuildExecutionError


def _discovery_requirements(
    context: BuildContext, domain: str
) -> dict[str, Any] | None:
    """Return typed discovery requirements, or None if any recipe's filter is open."""
    filters = [
        recipe.entity_filter
        for recipe in context.plan.recipes
        if recipe.domain == domain
    ]
    if any(not entity_filter.include_entity_types for entity_filter in filters):
        return None
    entity_types = {
        entity_type.strip()
        for entity_filter in filters
        for entity_type in entity_filter.include_entity_types
        if entity_type.strip()
    }
    if not entity_types:
        return None
    return {
        "include_entity_types": sorted(entity_types),
        "include_relation_targets": any(
            entity_filter.include_relation_targets for entity_filter in filters
        ),
    }


class _ChunkWriter:
    """Writes one domain's discovered IDs as numbered chunks of ``chunk_size``."""

    def __init__(
        self, *, context: BuildContext, domain: str, progress: DiscoverProgress
    ) -> None:
        self._context = context
        self._domain = domain
        self._progress = progress
        self._domain_progress = _ensure_domain_discover_progress(progress, domain)
        self._seen_ids: set[str] = set()
        self._buffer: list[str] = []

    def add(self, entity_ids: list[str]) -> None:
        """Queue the IDs not seen before and write every full chunk."""
        new_ids = [
            entity_id
            for entity_id in dict.fromkeys(entity_ids)
            if entity_id not in self._seen_ids
        ]
        self._seen_ids.update(new_ids)
        self._domain_progress.discovered_entities = len(self._seen_ids)
        self._buffer.extend(new_ids)

        chunk_size = self._context.options.chunk_size
        full = len(self._buffer) - len(self._buffer) % chunk_size
        for chunk_ids in chunk_list(self._buffer[:full], chunk_size):
            self._write(chunk_ids)
            _persist_discover_progress(self._context, self._progress)
        self._buffer = self._buffer[full:]

    def finish(self) -> None:
        """Write the last, partly filled chunk."""
        if self._buffer:
            self._write(self._buffer)
            self._buffer = []
        # A DomainComplete event can carry the adapter's own count.
        self._domain_progress.discovered_entities = len(self._seen_ids)

    def _write(self, chunk_ids: list[str]) -> None:
        index = self._domain_progress.chunk_count
        self._context.state.upsert_chunk(
            f"{self._domain}:{index:06d}", self._domain, chunk_ids
        )
        self._domain_progress.chunk_count = index + 1


def _ensure_domain_discover_progress(
    progress: DiscoverProgress,
    domain: str,
) -> DomainProgress:
    return progress.domains.setdefault(domain, DomainProgress())


def _discover_domain(
    *,
    context: BuildContext,
    domain: str,
    progress: DiscoverProgress,
) -> None:
    adapter = context.adapters.get(domain)
    if adapter is None:
        raise BuildExecutionError(
            f"No source adapter registered for domain '{domain}'."
        )

    context.state.delete_chunks_for_domain(domain)
    domain_progress = _ensure_domain_discover_progress(progress, domain)
    _persist_discover_progress(context, progress, force=True)

    geo_missing_units: set[str] | None = None
    geo_ready_units: set[str] = set()
    if domain == "geo":
        geo_status = _geo_coverage_status(context)
        _, geo_ready_units, missing = geo_status
        domain_progress.coverage = _set_geo_coverage_meta(context, status=geo_status)
        geo_missing_units = missing
        if not geo_missing_units:
            domain_progress.mode = "shared_ready"
            domain_progress.status = "shared_ready"
            domain_progress.last_event = "shared_ready"
            _persist_discover_progress(context, progress, force=True)
            return

    requirements = _discovery_requirements(context, domain)
    if domain == "geo" and geo_missing_units is not None:
        missing_entity_types = sorted(
            GeoSharedStore.units_to_entity_types(geo_missing_units)
        )
        if missing_entity_types:
            requirements = {
                "include_entity_types": missing_entity_types,
                "include_relation_targets": False,
            }

    seed_frontier: dict[str, list[str]] | None = None
    if domain == "geo" and geo_missing_units is not None and requirements:
        seed_frontier = _compute_geo_seed_frontier(
            context, geo_missing_units, ready_units=geo_ready_units
        )

    writer = _ChunkWriter(context=context, domain=domain, progress=progress)
    if requirements and isinstance(adapter, IncrementalFilteredDiscoveryAdapter):
        domain_progress.mode = "incremental_filtered"
        _start_discovery(context, progress, domain_progress, requirements)
        _discover_entities_incrementally(
            context=context,
            adapter=adapter,
            domain=domain,
            requirements=requirements,
            progress=progress,
            writer=writer,
            seed_frontier=seed_frontier,
        )
    elif requirements and isinstance(adapter, FilteredDiscoveryAdapter):
        domain_progress.mode = "filtered"
        _start_discovery(context, progress, domain_progress, requirements)
        writer.add(
            adapter.discover_entities_filtered(
                domain,
                requirements["include_entity_types"],
                requirements["include_relation_targets"],
            )
        )
    else:
        domain_progress.mode = "full"
        _start_discovery(context, progress, domain_progress)
        writer.add(adapter.discover_entities(domain))
    writer.finish()
    domain_progress.status = "complete"
    domain_progress.last_event = "domain_complete"
    _persist_discover_progress(context, progress, force=True)


def _start_discovery(
    context: BuildContext,
    progress: DiscoverProgress,
    domain_progress: DomainProgress,
    requirements: dict[str, Any] | None = None,
) -> None:
    """Record that discovery of a domain is running, with its type filter if any."""
    domain_progress.status = "running"
    if requirements:
        domain_progress.requested_entity_types = list(
            requirements["include_entity_types"]
        )
        domain_progress.include_relation_targets = requirements[
            "include_relation_targets"
        ]
    _persist_discover_progress(context, progress, force=True)


_PERSIST_DEBOUNCE_SECONDS: float = 2.0


def _persist_discover_progress(
    context: BuildContext,
    progress: DiscoverProgress,
    *,
    force: bool = False,
) -> None:
    now = time.monotonic()
    if (
        not force
        and (now - context._last_discover_persist_time) < _PERSIST_DEBOUNCE_SECONDS
    ):
        return
    context._last_discover_persist_time = now
    context.state.set_meta(
        "discover_progress",
        progress.model_dump(mode="json", exclude_none=True),
    )
    context.state.set_meta("discovered_chunks", context.state.count_chunks_by_domain())
    write_build_report(context)


def _apply_unit_event(
    unit_progress: UnitProgress,
    event: UnitStart | UnitBatch | BatchComplete | UnitComplete,
) -> None:
    match event:
        case UnitStart():
            unit_progress.raw_type = event.raw_type
            unit_progress.level = event.level
            unit_progress.source_unit = event.source_unit
            unit_progress.source_level = event.source_level
            unit_progress.batch_count = event.batch_count
            unit_progress.parent_count = event.parent_count
            unit_progress.status = "running"
        case UnitBatch():
            unit_progress.raw_type = event.raw_type
            unit_progress.level = event.level
            unit_progress.source_unit = event.source_unit
            unit_progress.source_level = event.source_level
            unit_progress.batch_index = event.batch_index
            unit_progress.batch_count = event.batch_count
            unit_progress.discovered_in_batch = event.discovered_in_batch
            unit_progress.discovered_total = event.discovered_total
            unit_progress.status = "running"
        case BatchComplete():
            unit_progress.raw_type = event.raw_type
            unit_progress.level = event.level
            unit_progress.source_unit = event.source_unit
            unit_progress.source_level = event.source_level
            unit_progress.batch_index = event.batch_index
            unit_progress.batch_count = event.batch_count
            unit_progress.completed_batches = event.completed_batches
            unit_progress.status = "running"
        case UnitComplete():
            unit_progress.raw_type = event.raw_type
            unit_progress.level = event.level
            unit_progress.source_unit = event.source_unit
            unit_progress.source_level = event.source_level
            unit_progress.batch_count = event.batch_count
            unit_progress.completed_batches = event.completed_batches
            unit_progress.discovered_entities = event.discovered_entities
            unit_progress.status = "complete"


def _merge_discover_progress_event(
    domain_progress: DomainProgress,
    event: DiscoveryProgressEvent,
) -> None:
    domain_progress.last_event = event.event
    match event:
        case DomainStart():
            domain_progress.status = "running"
            domain_progress.requested_entity_types = list(event.requested_entity_types)
            domain_progress.include_relation_targets = event.include_relation_targets
        case DomainComplete():
            domain_progress.status = "complete"
            domain_progress.requested_entity_types = list(event.requested_entity_types)
            if event.discovered_entities is not None:
                domain_progress.discovered_entities = event.discovered_entities
        case UnitStart() | UnitBatch() | BatchComplete() | UnitComplete():
            domain_progress.current_unit = event.unit
            unit_progress = domain_progress.units.setdefault(event.unit, UnitProgress())
            _apply_unit_event(unit_progress, event)


def _discover_entities_incrementally(
    *,
    context: BuildContext,
    adapter: IncrementalFilteredDiscoveryAdapter,
    domain: str,
    requirements: dict[str, Any],
    progress: DiscoverProgress,
    writer: _ChunkWriter,
    seed_frontier: dict[str, list[str]] | None = None,
) -> None:
    """Write the adapter's batches as they arrive and record its progress events."""
    domain_progress = _ensure_domain_discover_progress(progress, domain)

    def emit_entities(
        _unit: str,
        entity_ids: list[str],
        metadata: DiscoveryProgressEvent,
    ) -> None:
        _merge_discover_progress_event(domain_progress, metadata)
        writer.add(entity_ids)

    def emit_progress(payload: DiscoveryProgressEvent) -> None:
        _merge_discover_progress_event(domain_progress, payload)
        force = isinstance(payload, DomainStart | DomainComplete | UnitComplete)
        _persist_discover_progress(context, progress, force=force)

    adapter.discover_entities_filtered_incremental(
        domain,
        include_entity_types=requirements["include_entity_types"],
        include_relation_targets=requirements["include_relation_targets"],
        emit_entities=emit_entities,
        emit_progress=emit_progress,
        seed_frontier=seed_frontier,
    )
