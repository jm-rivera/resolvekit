"""Data Commons geo source adapter."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from resolvekit.builder.sources.datacommons.adapter import DataCommonsSourceAdapter
from resolvekit.builder.sources.datacommons.geo.discovery import (
    discover_entities_filtered_incremental,
)
from resolvekit.builder.sources.datacommons.geo.mappings import (
    DISCOVERY_PARENT_BATCH_SIZE,
)
from resolvekit.builder.sources.datacommons.geo.profile import GEO_DOMAIN_SPEC
from resolvekit.builder.sources.protocol import DiscoveryBatchFn, DiscoveryProgressFn


class DataCommonsGeoSourceAdapter(DataCommonsSourceAdapter):
    """Geo extraction adapter backed by Data Commons Python client."""

    def __init__(
        self,
        *,
        discovery_parent_batch_size: int = DISCOVERY_PARENT_BATCH_SIZE,
        wikidata_cache_dir: Path | None = None,
        dc_cache_dir: Path | None = None,
        **kwargs: Any,
    ):
        # Inspection discovers through the spec, so the batch size is bound there.
        spec = replace(
            GEO_DOMAIN_SPEC,
            discover_entities=partial(
                GEO_DOMAIN_SPEC.discover_entities,
                discovery_parent_batch_size=discovery_parent_batch_size,
            ),
            discover_entities_filtered=partial(
                GEO_DOMAIN_SPEC.discover_entities_filtered,
                discovery_parent_batch_size=discovery_parent_batch_size,
            ),
            fetch_raw_chunk=partial(
                GEO_DOMAIN_SPEC.fetch_raw_chunk,
                wikidata_cache_dir=wikidata_cache_dir,
            ),
        )
        super().__init__(spec, cache_dir=dc_cache_dir, **kwargs)
        self._discovery_parent_batch_size = discovery_parent_batch_size

    def discover_entities_filtered_incremental(
        self,
        domain: str,
        *,
        include_entity_types: list[str],
        include_relation_targets: bool,
        emit_entities: DiscoveryBatchFn,
        emit_progress: DiscoveryProgressFn,
        seed_frontier: dict[str, list[str]] | None = None,
    ) -> None:
        self._ensure_domain(domain)
        discover_entities_filtered_incremental(
            dc_api=self._dc_api,
            with_retries=self._runtime.with_retries,
            include_entity_types=include_entity_types,
            include_relation_targets=include_relation_targets,
            emit_entities=emit_entities,
            emit_progress=emit_progress,
            discovery_parent_batch_size=self._discovery_parent_batch_size,
            seed_frontier=seed_frontier,
        )
