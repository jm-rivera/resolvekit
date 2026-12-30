"""Acronym source for org entities."""

from resolvekit._core.engine import CandidateSource
from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
)
from resolvekit._packs.org._acronym import is_acronym_like

# Acronym scoring constants
ACRONYM_UPPERCASE_SCORE = 1.0
ACRONYM_MIXEDCASE_SCORE = 0.95


class OrgAcronymSource(CandidateSource):
    """Exact acronym lookup for organizations (EU, UN, IMF, NATO).

    Acronyms have their own lookup and do not depend on fuzzy matching.
    """

    tier = MatchTier.ACRONYM

    @property
    def name(self) -> str:
        return "org_acronym"

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        text = ctx.query.normalized.original  # Use original for case info
        text_norm = ctx.text_norm
        evidence: list[CandidateEvidence] = []

        if not self._is_acronym_like(text):
            return evidence

        entity_ids = ctx.store.lookup_name_exact(text_norm, name_kinds={"acronym"})

        for i, eid in enumerate(ctx.limit_exact(ctx.retain_eligible(entity_ids))):
            evidence.append(
                CandidateEvidence(
                    entity_id=eid,
                    source_name=self.name,
                    raw_score=ACRONYM_UPPERCASE_SCORE
                    if text.isupper()
                    else ACRONYM_MIXEDCASE_SCORE,
                    rank=i + 1,
                    matched_field="name.acronym",
                    matched_value=text_norm.upper(),
                    match_tier=self.tier,
                )
            )

        emit_candidate_evidence(
            ctx.trace,
            self.name,
            evidence,
            query=text_norm,
            is_acronym_like=True,
        )

        return evidence

    def _is_acronym_like(self, text: str) -> bool:
        return is_acronym_like(text)
