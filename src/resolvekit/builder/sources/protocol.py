"""Protocols for build-time source adapters.

An adapter is instantiated once per build run and holds connections and caches.
It covers discover, fetch and normalize for its domains.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol, TypeVar, runtime_checkable

from resolvekit.builder.inspection import DomainInspection

if TYPE_CHECKING:
    from resolvekit.builder.sources.datacommons.models import (
        NormalizedChunk,
        RawChunk,
    )
    from resolvekit.builder.sources.discovery_events import DiscoveryProgressEvent

T = TypeVar("T")


class SourceAdapter(Protocol):
    """Source adapter abstraction for extraction/normalization."""

    def discover_entities(self, domain: str) -> list[str]:
        """Discover entity IDs to be chunked for extraction."""

    def fetch_raw_chunk(self, domain: str, entity_ids: list[str]) -> RawChunk:
        """Fetch raw payload for a chunk of entities."""

    def normalize_raw_chunk(self, domain: str, raw_chunk: RawChunk) -> NormalizedChunk:
        """Normalize raw payload to canonical rows."""


@runtime_checkable
class FilteredDiscoveryAdapter(Protocol):
    """Explicit capability for type-aware discovery optimizations."""

    def discover_entities_filtered(
        self,
        domain: str,
        include_entity_types: list[str],
        include_relation_targets: bool,
    ) -> list[str]:
        """Discover entity IDs using caller-provided type requirements."""


DiscoveryBatchFn = Callable[[str, list[str], "DiscoveryProgressEvent"], None]
DiscoveryProgressFn = Callable[["DiscoveryProgressEvent"], None]


@runtime_checkable
class IncrementalFilteredDiscoveryAdapter(Protocol):
    """Explicit capability for streaming filtered discovery progress."""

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
        """Discover entities incrementally and emit progress + entity batches."""


@runtime_checkable
class InspectableSourceAdapter(Protocol):
    """Explicit capability for coverage inspection."""

    def inspect_domain(
        self,
        domain: str,
        *,
        include_entity_types: list[str],
        include_relation_targets: bool,
    ) -> DomainInspection:
        """Inspect source coverage for one domain."""


class RetryFn(Protocol):
    """Bounded retry wrapper callable used by source discovery/fetch flows."""

    def __call__(self, fn: Callable[..., T], **kwargs: Any) -> T: ...
