"""Generic Data Commons source adapter parameterized by a domain spec."""

from __future__ import annotations

from pathlib import Path

from resolvekit._core.util.normalization import TextNormalizer
from resolvekit.builder.inspection import DomainInspection
from resolvekit.builder.sources.datacommons.client import DataCommons
from resolvekit.builder.sources.datacommons.constants import (
    DEFAULT_ADAPTER_LANGUAGES,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_DC_INSTANCE,
    DEFAULT_MAX_CONCURRENT_REQUESTS,
)
from resolvekit.builder.sources.datacommons.models import NormalizedChunk, RawChunk
from resolvekit.builder.sources.datacommons.rows import normalize_bundle_to_rows
from resolvekit.builder.sources.datacommons.specs import DataCommonsDomainSpec


class DataCommonsSourceAdapter:
    """Generic Data Commons adapter delegating to a DataCommonsDomainSpec."""

    def __init__(
        self,
        spec: DataCommonsDomainSpec,
        *,
        languages: list[str] | None = None,
        dc_instance: str = DEFAULT_DC_INSTANCE,
        api_key: str | None = None,
        default_chunk_size: int = DEFAULT_CHUNK_SIZE,
        max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_REQUESTS,
        cache_dir: Path | None = None,
    ):
        self._spec = spec
        self._languages = languages or list(DEFAULT_ADAPTER_LANGUAGES)
        self._normalizer = TextNormalizer()
        self._runtime = DataCommons(
            dc_instance=dc_instance,
            api_key=api_key,
            default_chunk_size=default_chunk_size,
            max_concurrent_requests=max_concurrent_requests,
            cache_dir=cache_dir,
        )
        self._dc_api = spec.dc_api_factory(self._runtime)

    def discover_entities(self, domain: str) -> list[str]:
        self._ensure_domain(domain)
        return self._spec.discover_entities(
            dc_api=self._dc_api,
            with_retries=self._runtime.with_retries,
        )

    def discover_entities_filtered(
        self,
        domain: str,
        include_entity_types: list[str],
        include_relation_targets: bool,
    ) -> list[str]:
        self._ensure_domain(domain)
        return self._spec.discover_entities_filtered(
            dc_api=self._dc_api,
            with_retries=self._runtime.with_retries,
            include_entity_types=include_entity_types,
            include_relation_targets=include_relation_targets,
        )

    def inspect_domain(
        self,
        domain: str,
        *,
        include_entity_types: list[str],
        include_relation_targets: bool,
    ) -> DomainInspection:
        self._ensure_domain(domain)
        return self._spec.inspect_domain(
            dc_api=self._dc_api,
            with_retries=self._runtime.with_retries,
            include_entity_types=include_entity_types,
            include_relation_targets=include_relation_targets,
        )

    def fetch_raw_chunk(self, domain: str, entity_ids: list[str]) -> RawChunk:
        self._ensure_domain(domain)
        return self._spec.fetch_raw_chunk(
            entity_ids=entity_ids,
            dc_api=self._dc_api,
            languages=self._languages,
        )

    def normalize_raw_chunk(
        self,
        domain: str,
        raw_chunk: RawChunk,
    ) -> NormalizedChunk:
        self._ensure_domain(domain)
        return normalize_bundle_to_rows(
            domain=self._spec.domain,
            raw_chunk=raw_chunk,
            profile=self._spec.profile,
            text_normalize=self._normalizer.normalize,
            code_normalize=self._spec.code_normalizer.normalize_code,
        )

    def _ensure_domain(self, domain: str) -> None:
        self._spec.profile.ensure_domain(domain)
