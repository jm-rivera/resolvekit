"""Exact name source for org entities."""

from resolvekit.core.engine import CandidateSource
from resolvekit.core.engine.tier_utils import REASON_TO_MATCH_TIER
from resolvekit.core.explain import emit_candidates_generated
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    ReasonCode,
)


class OrgExactNameSource(CandidateSource):
    """Exact name lookup for org entities.

    Searches aliases alongside the highest-priority matching name kind.
    """

    @property
    def name(self) -> str:
        return "org_exact_name"

    @property
    def reason_code(self) -> ReasonCode:
        return ReasonCode.EXACT_NAME_MATCH

    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "org"

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        text_norm = ctx.text_norm
        _tier = REASON_TO_MATCH_TIER.get(self.reason_code)
        matches: dict[str, tuple[str, float]] = {}
        for name_kind, score in [
            ("canonical", 1.0),
            ("legal", 0.98),
            ("short", 0.95),
        ]:
            for eid in ctx.store.lookup_name_exact(text_norm, name_kinds={name_kind}):
                matches[eid] = (name_kind, score)
            if matches:
                break

        for eid in ctx.store.lookup_name_exact(text_norm, name_kinds={"alias"}):
            # National agency abbreviations are scoped to a donor. A bare
            # "IN" or "DC" cannot identify Innovation Norway or Dubai Cares.
            # Keep BYOD aliases and multilateral acronyms available globally.
            if eid.startswith("org/oecd:agency:"):
                donor = eid.split(":")[2]
                if text_norm.isdecimal() or (
                    donor.isalpha()
                    and len(text_norm) <= 3
                    and not ctx.context.country
                    and not ctx.context.parent_ids
                ):
                    continue
            matches.setdefault(eid, ("alias", 0.95))

        evidence = [
            CandidateEvidence(
                entity_id=eid,
                source_name=self.name,
                raw_score=score,
                rank=rank,
                matched_field=f"name.{kind}",
                matched_value=text_norm,
                match_tier=_tier,
            )
            for rank, (eid, (kind, score)) in enumerate(
                list(matches.items())[: ctx.budget], start=1
            )
        ]

        emit_candidates_generated(
            ctx.trace,
            self.name,
            len(evidence),
            entity_ids=[e.entity_id for e in evidence],
            query=text_norm,
        )

        return evidence
