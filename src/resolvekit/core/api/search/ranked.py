"""Ranked retrieval shared by diagnostics and snap, outside the decision cache."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, NamedTuple

from resolvekit.core.api.query.context import _normalize_domain
from resolvekit.core.engine.enrichment import derive_parent_context, first_found
from resolvekit.core.linking.exact_code import check_deadline
from resolvekit.core.model import ResolutionStatus

if TYPE_CHECKING:
    from collections.abc import Callable

    from resolvekit.core.api.query.prepare import QueryPreparer
    from resolvekit.core.engine.interfaces import PipelineResult, ResolverBackend
    from resolvekit.core.model import (
        Candidate,
        CandidateSummary,
        EntityRecord,
        Query,
        ResolutionContext,
        ResolutionResult,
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
    with_records: bool = True,
    deadline: float | None = None,
    failed: list[ResolutionResult] | None = None,
) -> list[CandidateSummary]:
    """Return ranked evidence independently of the verdict's preview.

    ``with_records=False`` leaves names, types and parents out of the summaries,
    which saves loading a record and its parents for every hit. *failed* collects
    the result of a search that failed, in whole or in part.

    Raises:
        TimeoutError: If *deadline* passes before the search is complete.
    """
    from resolvekit.core.engine import build_candidate_summary
    from resolvekit.core.util.normalization import NormalizationError

    if not isinstance(text, str) or not text or not text.strip():
        return []
    try:
        query, ctx = preparer.prepare_query(text, context, _normalize_domain(domain))
    except NormalizationError:
        return []
    details = _run_among(
        runner, query, ctx, allowed_identities, ranked=True, deadline=deadline
    )
    if details is not None:
        check_deadline(deadline)
        _collect_failure(details.result, failed)
        candidates = (details.candidates or [])[:top_k]
        # Snap reads only the ID, pack, score, tier and spelling-correction flag
        # of each hit. Diagnostics also displays names, types and parents.
        records = _ranked_records(candidates, runner) if with_records else {}
        return [
            _enrich_summary(
                build_candidate_summary(candidate),
                candidate._origin_pack_id or details.pack_id,
                records.get((candidate._origin_pack_id, candidate.entity_id)),
            )
            for candidate in candidates
        ]

    # Any other backend knows only the public signature.
    details = runner.resolve_detailed(query, ctx, deadline=deadline)
    check_deadline(deadline)
    _collect_failure(details.result, failed)
    summaries = list(details.result.candidates)
    seen = {summary.entity_id for summary in summaries}
    extras = [c for c in details.candidates or () if c.entity_id not in seen]
    pack_id = details.pack_id or runner.lookup_pack_id()
    summaries.extend(
        _enrich_summary(
            build_candidate_summary(candidate),
            pack_id,
            _hit_record(candidate.entity_id, runner.get_entity)
            if with_records
            else None,
        )
        for candidate in extras
    )
    if allowed_identities is not None:
        summaries = [
            summary
            for summary in summaries
            if (summary.pack_id, summary.entity_id) in allowed_identities
            or (None, summary.entity_id) in allowed_identities
        ]
    return summaries[:top_k]


def decide_among(
    runner: ResolverBackend,
    preparer: QueryPreparer,
    text: str,
    *,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    allowed_identities: frozenset[tuple[str | None, str]],
    deadline: float | None,
) -> ResolutionResult | None:
    """Decide what *text* means when only the allowed entities exist.

    Returns None for a backend that cannot limit its search.

    Raises:
        TimeoutError: If *deadline* passes before the search is complete.
    """
    query, ctx = preparer.prepare_query(text, context, _normalize_domain(domain))
    details = _run_among(
        runner, query, ctx, allowed_identities, ranked=False, deadline=deadline
    )
    check_deadline(deadline)
    return None if details is None else details.result


def _run_among(
    runner: ResolverBackend,
    query: Query,
    context: ResolutionContext,
    allowed_identities: frozenset[tuple[str | None, str]] | None,
    *,
    ranked: bool,
    deadline: float | None,
) -> PipelineResult | None:
    """Search among the allowed entities, or return None if *runner* cannot."""
    from resolvekit.core.engine.multi_runner import MultiPackRunner
    from resolvekit.core.engine.runner import PipelineRunner

    if isinstance(runner, MultiPackRunner):
        return runner.resolve_detailed(
            query,
            context,
            _ranked=ranked,
            _allowed=allowed_identities,
            deadline=deadline,
        )
    if not isinstance(runner, PipelineRunner):
        return None
    allowed = (
        None
        if allowed_identities is None
        else frozenset(
            entity_id
            for pack_id, entity_id in allowed_identities
            if pack_id is None or pack_id == runner.lookup_pack_id()
        )
    )
    return runner.resolve_detailed(
        query, context, _ranked=ranked, _allowed=allowed, deadline=deadline
    )


def _collect_failure(
    result: ResolutionResult, failed: list[ResolutionResult] | None
) -> None:
    result = result._unless_undecided()
    if failed is not None and result.status is ResolutionStatus.ERROR:
        failed.append(result)


class _HitRecord(NamedTuple):
    entity: EntityRecord
    parent_name: str | None
    parent_country: str | None


def _hit_record(
    entity_id: str, get_entity: Callable[[str], EntityRecord | None]
) -> _HitRecord | None:
    entity = get_entity(entity_id)
    if entity is None:
        return None
    return _HitRecord(entity, *derive_parent_context(entity, get_entity))


def _ranked_records(
    candidates: list[Candidate],
    runner: ResolverBackend,
) -> dict[tuple[str | None, str], _HitRecord]:
    ids_by_pack: dict[str | None, list[str]] = defaultdict(list)
    for candidate in candidates:
        ids_by_pack[candidate._origin_pack_id].append(candidate.entity_id)
    records: dict[tuple[str | None, str], _HitRecord] = {}
    for pack, ids in ids_by_pack.items():
        if pack is None:
            source = runner
        elif pack in runner.available_packs:
            try:
                source = runner.store_for_domain(pack)
            except ValueError:
                continue
        else:
            continue
        for entity_id, entity in source.bulk_get_entities(ids).items():
            records[(pack, entity_id)] = _HitRecord(
                entity,
                *derive_parent_context(
                    entity, first_found(source.get_entity, runner.get_entity)
                ),
            )
    return records


def _enrich_summary(
    summary: CandidateSummary,
    pack_id: str | None,
    record: _HitRecord | None,
) -> CandidateSummary:
    return summary.model_copy(
        update={
            "canonical_name": record.entity.canonical_name if record else None,
            "entity_type": record.entity.entity_type if record else None,
            "pack_id": pack_id,
            "parent_name": record.parent_name if record else None,
            "parent_country": record.parent_country if record else None,
        }
    )
