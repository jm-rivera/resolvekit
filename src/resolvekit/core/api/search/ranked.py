"""Ranked retrieval shared by diagnostics and snap, outside the decision cache."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from resolvekit.core.api.query.context import _normalize_domain

if TYPE_CHECKING:
    from resolvekit.core.api.query.prepare import QueryPreparer
    from resolvekit.core.engine.interfaces import ResolverBackend
    from resolvekit.core.model import (
        Candidate,
        CandidateSummary,
        EntityRecord,
        ResolutionContext,
    )


def ranked_search(
    runner: ResolverBackend,
    preparer: QueryPreparer,
    text: str,
    *,
    top_k: int = 10,
    domain: str | list[str] | None = None,
    context: ResolutionContext | None = None,
    allowed_identities: frozenset[tuple[str | None, str]] | None = None,
) -> list[CandidateSummary]:
    """Return ranked evidence independently of the verdict's preview."""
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
    if isinstance(runner, (PipelineRunner, MultiPackRunner)):
        if isinstance(runner, MultiPackRunner):
            details = runner.resolve_detailed(
                query, ctx, _ranked=True, _allowed=allowed_identities
            )
        else:
            allowed = (
                None
                if allowed_identities is None
                else frozenset(
                    entity_id
                    for pack_id, entity_id in allowed_identities
                    if pack_id is None or pack_id == runner.lookup_pack_id()
                )
            )
            details = runner.resolve_detailed(
                query, ctx, _ranked=True, _allowed=allowed
            )
        candidates = (details.candidates or [])[:top_k]
        # Snap needs only the candidate identity and score until it pivots a
        # winner. Diagnostics also displays names and types.
        records = (
            _ranked_records(candidates, runner) if allowed_identities is None else {}
        )
        return [
            _enrich_summary(
                build_candidate_summary(candidate),
                candidate._origin_pack_id or details.pack_id,
                records.get((candidate._origin_pack_id, candidate.entity_id)),
            )
            for candidate in candidates
        ]

    details = runner.resolve_detailed(query, ctx)
    summaries = list(details.result.candidates)
    seen = {summary.entity_id for summary in summaries}
    for candidate in details.candidates or ():
        if candidate.entity_id not in seen:
            summaries.append(
                _enrich_summary(
                    build_candidate_summary(candidate),
                    details.pack_id or runner.lookup_pack_id(),
                    runner.get_entity(candidate.entity_id),
                )
            )
    if allowed_identities is not None:
        summaries = [
            summary
            for summary in summaries
            if (summary.pack_id, summary.entity_id) in allowed_identities
            or (None, summary.entity_id) in allowed_identities
        ]
    return summaries[:top_k]


def _ranked_records(
    candidates: list[Candidate],
    runner: ResolverBackend,
) -> dict[tuple[str | None, str], EntityRecord]:
    ids_by_pack: dict[str | None, list[str]] = defaultdict(list)
    for candidate in candidates:
        ids_by_pack[candidate._origin_pack_id].append(candidate.entity_id)
    records: dict[tuple[str | None, str], EntityRecord] = {}
    for pack, ids in ids_by_pack.items():
        if pack is None:
            found = runner.bulk_get_entities(ids)
        elif pack in runner.available_packs:
            try:
                store = runner.store_for_domain(pack)
            except ValueError:
                continue
            found = store.bulk_get_entities(ids)
        else:
            continue
        records.update(
            {(pack, entity_id): record for entity_id, record in found.items()}
        )
    return records


def _enrich_summary(
    summary: CandidateSummary,
    pack_id: str | None,
    entity: EntityRecord | None,
) -> CandidateSummary:
    return summary.model_copy(
        update={
            "canonical_name": entity.canonical_name if entity else None,
            "entity_type": entity.entity_type if entity else None,
            "pack_id": pack_id,
        }
    )
