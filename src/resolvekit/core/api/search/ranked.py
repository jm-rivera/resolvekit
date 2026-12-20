"""Ranked retrieval shared by diagnostics and snap, outside the decision cache."""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit.core.api.query.context import _normalize_domain

if TYPE_CHECKING:
    from resolvekit.core.api.query.prepare import QueryPreparer
    from resolvekit.core.engine.interfaces import ResolverBackend
    from resolvekit.core.model import CandidateSummary, ResolutionContext


def ranked_search(
    runner: ResolverBackend,
    preparer: QueryPreparer,
    text: str,
    *,
    top_k: int = 10,
    domain: str | list[str] | None = None,
    context: ResolutionContext | None = None,
) -> list[CandidateSummary]:
    """Reuse the enriched summaries and hydrate additional hits on demand."""
    from resolvekit.core.engine import build_candidate_summary
    from resolvekit.core.engine.multi_runner import MultiPackRunner
    from resolvekit.core.engine.runner import PipelineRunner
    from resolvekit.core.util.normalization import NormalizationError

    if not isinstance(text, str) or not text or not text.strip():
        return []
    try:
        query, ctx = preparer.prepare_query(text, context, _normalize_domain(domain))
    except NormalizationError:
        return []
    pipeline_result = runner.resolve_detailed(query, ctx)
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
    fallback_pack_id = pack_id or runner.lookup_pack_id()
    enriched_count = len(result.candidates)
    builtin_runner = isinstance(runner, (PipelineRunner, MultiPackRunner))
    # A policy may replace visible summaries without changing the ranked tail.
    extras = [
        _enrich_summary(
            build_candidate_summary(c),
            fallback_pack_id,
            runner=runner,
            origin_pack_id=c._origin_pack_id if builtin_runner else None,
        )
        for c in candidates[enriched_count:top_k]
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
