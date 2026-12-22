"""Exact code source for org entities."""

import re

from resolvekit.core.engine import CandidateSource
from resolvekit.core.engine.tier_utils import REASON_TO_MATCH_TIER
from resolvekit.core.explain.helpers import emit_candidate_evidence
from resolvekit.core.linking.record_links import shared_code_owner
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    ReasonCode,
)
from resolvekit.shared.sources.code_helpers import (
    EXPLICIT_CODE_SYSTEMS,
    evidence_from_code_hits,
)

# Code patterns for org entities
WIKIDATA_PATTERN = re.compile(r"^q\d+$", re.IGNORECASE)


class OrgExactCodeSource(CandidateSource):
    """Exact code lookup for org entities.

    Supports:
    - Wikidata QID (Q458 for EU)
    - Internal org IDs
    - Registry IDs
    """

    @property
    def name(self) -> str:
        return "org_exact_code"

    @property
    def reason_code(self) -> ReasonCode:
        return ReasonCode.EXACT_CODE_MATCH

    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "org"

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        text = ctx.text_norm
        evidence: list[CandidateEvidence] = []

        _tier = REASON_TO_MATCH_TIER.get(self.reason_code)
        # Try Wikidata
        if WIKIDATA_PATTERN.match(text):
            entity_ids = ctx.store.lookup_code("wikidata", text.lower())
            for i, eid in enumerate(ctx.limit_exact(ctx.retain_eligible(entity_ids))):
                evidence.append(
                    CandidateEvidence(
                        entity_id=eid,
                        source_name=self.name,
                        raw_score=1.0,
                        rank=i + 1,
                        matched_field="code.wikidata",
                        matched_value=text.upper(),
                        match_tier=_tier,
                    )
                )

        # Catch-all fallback when prioritized lookups miss
        if not evidence:
            # Bare text matches a code only on the record it belongs to. "807" is
            # North Macedonia's ISO number and the code UNEP shares with the UN
            # record, so UNEP matches it only when the caller names the system.
            hits = [
                (eid, system)
                for eid, system in ctx.store.lookup_code_any(text)
                if shared_code_owner(ctx.store.get_entity(eid), system) is None
            ]
            user_hits = {
                (eid, system)
                for system in {system for _, system in hits} & EXPLICIT_CODE_SYSTEMS
                for eid in ctx.store.lookup_user_code(system, text)
            }
            evidence = evidence_from_code_hits(
                [
                    hit
                    for hit in hits
                    if hit[1] not in EXPLICIT_CODE_SYSTEMS or hit in user_hits
                ],
                source_name=self.name,
                matched_value=ctx.query.raw_text,
                budget=ctx.budget,
                context=ctx,
                match_tier=_tier,
            )

        emit_candidate_evidence(
            ctx.trace,
            self.name,
            evidence,
            query=text,
        )

        return evidence
