"""The implementation of ``Resolver.diagnostics.inspect``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._core.engine.interfaces import PipelineResult
from resolvekit._core.entity_types import has_type
from resolvekit._core.linking.exact_code import padded_cik
from resolvekit._core.model.inspection import InspectionReport, InspectMatch
from resolvekit._core.util.lookup_input import without_lone_surrogates
from resolvekit._core.util.normalization import NormalizationError

if TYPE_CHECKING:
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.model import EntityRecord


def _run_inspection(
    *,
    resolver: Resolver,
    text: str,
    domain: str | list[str] | None = None,
) -> InspectionReport:
    """Build a diagnostic InspectionReport for *text*.

    Shows exact-code matches, exact-name matches, and the top-5 fuzzy
    candidates unfiltered by the decision policy.

    Args:
        resolver: The Resolver instance to inspect through.
        text: Raw query text.
        domain: Optional domain filter (same semantics as Resolver.resolve).

    Returns:
        InspectionReport — always returns a report, never raises on bad input.
    """
    from resolvekit._core.api.query.context import _normalize_domain

    if not isinstance(text, str) or not text.strip():
        return InspectionReport(
            query=text if isinstance(text, str) else "", normalized=""
        )
    text = without_lone_surrogates(text)

    try:
        query, context = resolver._prepare_query(text, None, _normalize_domain(domain))
    except (NormalizationError, ValueError):
        return InspectionReport(query=text, normalized="")

    normalized_text = query.normalized.normalized
    runner = resolver._runner

    pack_filter: frozenset[str] | None = (
        frozenset(query.domains) if query.domains else None
    )

    def is_searched(pack_id: str, entity: EntityRecord | None) -> bool:
        return entity is None or has_type(
            entity.entity_type, context._types_in(pack_id)
        )

    code_matches: list[InspectMatch] = []
    seen_code_ids: set[str] = set()
    for system in sorted(runner.available_code_systems):
        # The owning pack's code normalizer gives the store's value_norm.
        # TextNormalizer is for names.
        code_norm = runner.normalize_code_value(
            system, normalized_text, pack_filter=pack_filter
        )
        hits = runner.lookup_code_attributed(
            system=system, value_norm=code_norm, pack_filter=pack_filter
        )
        if not hits and (alternate := padded_cik(system, code_norm)):
            code_norm = alternate
            hits = runner.lookup_code_attributed(
                system=system, value_norm=code_norm, pack_filter=pack_filter
            )
        for store_pack_id, eid in hits:
            if eid in seen_code_ids:
                continue
            seen_code_ids.add(eid)
            entity = runner.get_entity(eid)
            if not is_searched(store_pack_id, entity):
                continue
            code_matches.append(
                InspectMatch(
                    entity_id=eid,
                    canonical_name=entity.canonical_name if entity else None,
                    pack_id=store_pack_id or None,
                    entity_type=entity.entity_type if entity else None,
                    matched_field=f"code.{system}",
                    matched_value=code_norm,
                )
            )

    name_matches: list[InspectMatch] = []
    seen_name_ids: set[str] = set()
    for store_pack_id, eid in runner.lookup_name_exact(
        value=normalized_text, pack_filter=pack_filter
    ):
        if eid in seen_name_ids:
            continue
        seen_name_ids.add(eid)
        entity = runner.get_entity(eid)
        if not is_searched(store_pack_id, entity):
            continue
        name_matches.append(
            InspectMatch(
                entity_id=eid,
                canonical_name=entity.canonical_name if entity else None,
                pack_id=store_pack_id or None,
                entity_type=entity.entity_type if entity else None,
                matched_field="name",
                matched_value=normalized_text,
            )
        )

    fuzzy_candidates: list[InspectMatch] = []
    pipeline_result = runner.resolve_detailed(query, context)
    if isinstance(pipeline_result, PipelineResult):
        # The candidates already carry their name, type and pack.
        for summary in pipeline_result.result.candidates[:5]:
            fuzzy_candidates.append(
                InspectMatch(
                    entity_id=summary.entity_id,
                    canonical_name=summary.canonical_name,
                    pack_id=summary.pack_id,
                    entity_type=summary.entity_type,
                )
            )

    return InspectionReport(
        query=text,
        normalized=normalized_text,
        exact_code_matches=code_matches,
        exact_name_matches=name_matches,
        fuzzy_candidates=fuzzy_candidates,
    )
