"""Exact code source for custom entities."""

from resolvekit.core.engine import CandidateSource
from resolvekit.core.explain.helpers import emit_candidate_evidence
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
)
from resolvekit.shared.sources import evidence_from_code_hits


class CustomExactCodeSource(CandidateSource):
    """Exact code lookup for custom entities.

    Uses a catch-all ``lookup_code_any`` over all systems — custom packs have
    no catalog cross-reference noise, so the geo-style allowlist is unnecessary.
    """

    tier = MatchTier.EXACT_CODE

    @property
    def name(self) -> str:
        return "custom_exact_code"

    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "custom"

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        text_norm = ctx.text_norm

        hits = ctx.store.lookup_code_any(text_norm)
        evidence = evidence_from_code_hits(
            hits,
            source_name=self.name,
            matched_value=ctx.query.raw_text,
            budget=ctx.budget,
            context=ctx,
        )

        emit_candidate_evidence(
            ctx.trace,
            self.name,
            evidence,
            query=text_norm,
        )

        return evidence
