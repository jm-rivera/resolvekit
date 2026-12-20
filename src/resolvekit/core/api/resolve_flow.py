"""ResolveFlow — per-call resolution orchestrator.

Owns lookup preparation, pipeline execution, and result finalization.
Depends on ``ResolverBackend`` (protocol) and collaborators injected at
construction time.

The facade caches decisions before entity hydration on ordinary untimed calls.
The facade attaches call provenance after a decision leaves the cache.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from resolvekit.core.api.loading import _normalize_domain
from resolvekit.core.model import (
    ResolutionContext,
    ResolutionResult,
)

if TYPE_CHECKING:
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
    """

    def __init__(
        self,
        *,
        runner: ResolverBackend,
        query_preparer: QueryPreparer,
        group_api: GroupAPI,
    ) -> None:
        self._runner = runner
        self._query_preparer = query_preparer
        self._group_api = group_api

    def resolve_inner(
        self,
        text: str,
        *,
        normalized_domain: frozenset[str] | None,
        context: ResolutionContext | None,
        deadline: float | None = None,
        on_detailed: Callable[[Query, PipelineResult], None] | None = None,
        trace_sink: TraceSink | None = None,
    ) -> ResolutionResult:
        """Resolve a validated row, collecting pipeline details only on request."""
        from resolvekit.core.util.normalization import NormalizationError

        try:
            query, ctx = self._query_preparer.prepare_query(
                text, context, normalized_domain
            )
        except NormalizationError:
            return self._query_preparer.invalid_query_result()

        if on_detailed is None:
            result = self._runner.resolve(query, ctx, deadline=deadline)
        else:
            details = self._runner.resolve_detailed(
                query, ctx, deadline=deadline, trace_sink=trace_sink
            )
            on_detailed(query, details)
            result = details.result
        return self._group_api.apply_group_preference_tiebreak(
            result.model_copy(update={"query_text": text})
        )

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
        from resolvekit.core.engine.multi_runner import MultiPackRunner
        from resolvekit.core.engine.runner import PipelineRunner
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
        builtin_runner = isinstance(self._runner, (PipelineRunner, MultiPackRunner))
        if builtin_runner and all(c._origin_pack_id is not None for c in candidates):
            # A summary can exist without full details. Exclude the visible
            # identities before taking the remaining ranks.
            visible = {
                (
                    summary.pack_id or result.pack_id or fallback_pack_id,
                    summary.entity_id,
                )
                for summary in result.candidates
            }
            tail = [
                candidate
                for candidate in candidates
                if (candidate._origin_pack_id, candidate.entity_id) not in visible
            ][: top_k - enriched_count]
        else:
            tail = candidates[enriched_count:top_k]

        extras = [
            _enrich_summary(
                build_candidate_summary(c),
                fallback_pack_id,
                runner=self._runner,
                origin_pack_id=c._origin_pack_id if builtin_runner else None,
            )
            for c in tail
        ]
        return list(result.candidates) + extras


def _enrich_summary(
    summary: CandidateSummary,
    pack_id: str | None,
    *,
    runner: ResolverBackend,
    origin_pack_id: str | None,
) -> CandidateSummary:
    """Enrich a CandidateSummary with entity data from the runner."""
    if origin_pack_id is None:
        entity = runner.get_entity(summary.entity_id)
    else:
        entity = None
        # store_for_domain accepts prefix matches. Here the producing pack is
        # already known, so a similarly named pack cannot stand in for it.
        if origin_pack_id in runner.available_packs:
            try:
                store = runner.store_for_domain(origin_pack_id)
            except ValueError:
                pass
            else:
                entity = store.get_entity(summary.entity_id)
    return summary.model_copy(
        update={
            "canonical_name": entity.canonical_name if entity else None,
            "entity_type": entity.entity_type if entity else None,
            "pack_id": origin_pack_id or summary.pack_id or pack_id,
        }
    )
