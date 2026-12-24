"""Exact name source for custom entities."""

from collections.abc import Sequence

from rapidfuzz.distance import OSA

from resolvekit.core.engine import CandidateSource
from resolvekit.core.explain.helpers import emit_candidate_evidence
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
    ReasonCode,
)


class CustomExactNameSource(CandidateSource):
    """Exact name lookup for custom entities.

    Canonical names return raw score 1.0; aliases return 0.95.
    Canonical wins on collision (id-sorted, budget-capped, no hierarchy ordering
    since custom packs have no type specificity).
    """

    @property
    def name(self) -> str:
        return "custom_exact_name"

    @property
    def reason_code(self) -> ReasonCode:
        return ReasonCode.EXACT_NAME_MATCH

    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "custom"

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        return evidence_for_names(ctx, [ctx.text_norm], source_name=self.name)


def evidence_for_names(
    ctx: GenerationContext, names: Sequence[str], *, source_name: str
) -> list[CandidateEvidence]:
    """Return exact-name evidence for the eligible owners of stored *names*.

    A name that differs from the query carries its edit distance, which marks
    the match as a spelling correction.
    """
    # Merge canonical + alias by entity_id; canonical wins on collision.
    merged: dict[str, tuple[float, str, str]] = {}
    for name in names:
        for eid in ctx.store.lookup_name_exact(name, name_kinds={"canonical"}):
            merged.setdefault(eid, (1.0, "name.canonical", name))
    for name in names:
        for eid in ctx.store.lookup_name_exact(
            name, name_kinds={"alias", "endonym", "exonym"}
        ):
            merged.setdefault(eid, (0.95, "name.alias", name))

    # Sort by (name_kind_priority, entity_id) for a deterministic budget cap.
    # No type-specificity ordering, since custom packs have no entity hierarchy.
    def _sort_key(eid: str) -> tuple[int, str]:
        _score, field, _name = merged[eid]
        return (0 if field == "name.canonical" else 1, eid)

    ordered = sorted(ctx.retain_eligible(merged), key=_sort_key)

    evidence: list[CandidateEvidence] = []
    for rank, eid in enumerate(ctx.limit_exact(ordered), start=1):
        raw_score, matched_field, name = merged[eid]
        distance = OSA.distance(ctx.text_norm, name)
        evidence.append(
            CandidateEvidence(
                entity_id=eid,
                source_name=source_name,
                raw_score=raw_score,
                rank=rank,
                matched_field=matched_field,
                matched_value=name,
                signals={"symspell_edit_distance": float(distance)} if distance else {},
                match_tier=MatchTier.EXACT_NAME,
            )
        )

    emit_candidate_evidence(ctx.trace, source_name, evidence, query=ctx.text_norm)
    return evidence
