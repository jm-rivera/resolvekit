"""ResolveFlow — per-call resolution orchestrator.

Owns lookup preparation, pipeline execution, and result finalization.
Depends on ``ResolverBackend`` (protocol) and collaborators injected at
construction time.

The decision cache is used only without hydration, deadlines or diagnostics.
The facade attaches call provenance after a decision leaves the cache.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from resolvekit.core.api.loading import _normalize_domain
from resolvekit.core.model import (
    ResolutionContext,
    ResolutionResult,
)

if TYPE_CHECKING:
    from resolvekit.core.api.cache import _QueryCache
    from resolvekit.core.api.group_api import GroupAPI
    from resolvekit.core.api.query_prep import QueryPreparer
    from resolvekit.core.engine.interfaces import PipelineResult, ResolverBackend
    from resolvekit.core.explain import TraceSink
    from resolvekit.core.model import CandidateSummary, Query


class ResolveFlow:
    """Per-call resolution orchestrator.

    Constructed once in ``Resolver.__init__`` and reused across all calls.

    Args:
        runner: ``ResolverBackend`` for the hot resolve/get_entity paths.
        query_preparer: ``QueryPreparer`` for normalize/prepare/invalid helpers.
        group_api: ``GroupAPI`` for the group-preference tiebreak step.
        query_cache: Optional ``_QueryCache`` instance; ``None`` disables caching.
    """

    def __init__(
        self,
        *,
        runner: ResolverBackend,
        query_preparer: QueryPreparer,
        group_api: GroupAPI,
        query_cache: _QueryCache | None,
    ) -> None:
        self._runner = runner
        self._query_preparer = query_preparer
        self._group_api = group_api
        self._query_cache = query_cache

    def resolve_inner(
        self,
        text: str,
        *,
        normalized_domain: frozenset[str] | None,
        context: ResolutionContext | None,
        include_entity: bool,
        timeout: float | None,
        deadline: float | None = None,
        on_detailed: Callable[[Query, PipelineResult], None] | None = None,
        trace_sink: TraceSink | None = None,
    ) -> ResolutionResult:
        """Resolve a validated row, collecting pipeline details only on request."""
        from resolvekit.core.util.normalization import NormalizationError

        original_text = text
        if not text or not text.strip():
            return self._query_preparer.invalid_query_result()
        if deadline is None and timeout is not None:
            deadline = time.monotonic() + timeout
        try:
            query, ctx = self._query_preparer.prepare_query(
                text, context, normalized_domain
            )
        except NormalizationError:
            return self._query_preparer.invalid_query_result()

        def _do_resolve() -> ResolutionResult:
            if on_detailed is None:
                result = self._runner.resolve(query, ctx, deadline=deadline)
            else:
                details = self._runner.resolve_detailed(
                    query, ctx, deadline=deadline, trace_sink=trace_sink
                )
                on_detailed(query, details)
                result = details.result
            return self._finalize(result, original_text, include_entity)

        # Cache applies only when no per-call options complicate the result.
        # include_entity and timeout both produce call-specific results, so
        # they bypass the cache.
        if (
            self._query_cache is not None
            and not include_entity
            and deadline is None
            and on_detailed is None
        ):
            cached = self._query_cache.get_or_call(
                raw_text=query.raw_text,
                context=ctx,
                domains=query.domains,
                inner=_do_resolve,
            )
            # The key holds the prepared query, which can be length-truncated.
            if cached.query_text != original_text:
                cached = cached.model_copy(update={"query_text": original_text})
            return cached
        return _do_resolve()

    def _finalize(
        self, result: ResolutionResult, text: str, include_entity: bool
    ) -> ResolutionResult:
        result = result.model_copy(update={"query_text": text})
        result = self._group_api.apply_group_preference_tiebreak(result)
        if include_entity and result.entity_id and result.is_resolved:
            entity = self._runner.get_entity(result.entity_id)
            if entity is not None:
                result = result.model_copy(update={"entity": entity})
        return result

    def search_internal(
        self,
        text: str,
        *,
        top_k: int = 10,
        domain: str | list[str] | None = None,
        context: ResolutionContext | None = None,
    ) -> list[CandidateSummary]:
        """Internal search returning enriched candidate summaries.

        Delegated to by ``diagnostics.search``.
        """
        from resolvekit.core.engine import build_candidate_summary
        from resolvekit.core.util.normalization import NormalizationError

        if not isinstance(text, str) or not text or not text.strip():
            return []
        try:
            query, ctx = self._query_preparer.prepare_query(
                text, context, _normalize_domain(domain)
            )
        except NormalizationError:
            return []
        pipeline_result = self._runner.resolve_detailed(query, ctx)
        result = pipeline_result.result
        candidates = pipeline_result.candidates
        pack_id = pipeline_result.pack_id
        # The pipeline already enriched up to DEFAULT_TOP_K_RESULTS (5) candidates
        # with canonical_name/entity_type/pack_id; reuse them when top_k is in range.
        if top_k <= len(result.candidates):
            return list(result.candidates[:top_k])
        if not candidates:
            return list(result.candidates)
        # Slow path: top_k exceeds the enriched-candidates cap.
        fallback_pack_id = pack_id or self._runner.lookup_pack_id()
        enriched_count = len(result.candidates)
        extras = [
            _enrich_summary(
                build_candidate_summary(c), fallback_pack_id, runner=self._runner
            )
            for c in candidates[enriched_count:top_k]
        ]
        return list(result.candidates) + extras


def _enrich_summary(
    summary: CandidateSummary,
    pack_id: str | None,
    *,
    runner: ResolverBackend,
) -> CandidateSummary:
    """Enrich a CandidateSummary with entity data from the runner."""
    entity = runner.get_entity(summary.entity_id)
    return summary.model_copy(
        update={
            "canonical_name": entity.canonical_name if entity else None,
            "entity_type": entity.entity_type if entity else None,
            "pack_id": summary.pack_id or pack_id,
        }
    )
