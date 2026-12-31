"""Exact code source for org entities."""

import re

from resolvekit._core.engine import CandidateSource
from resolvekit._core.engine.name_lookup import EXPLICIT_CODE_SYSTEMS
from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.linking.record_links import shared_code_owners
from resolvekit._core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
)
from resolvekit._shared.sources.code_helpers import (
    evidence_from_code_hits,
    identifier_hits,
    retired_identifier_hits,
)

WIKIDATA_PATTERN = re.compile(r"^q\d+$", re.IGNORECASE)


class OrgExactCodeSource(CandidateSource):
    """Exact code lookup for org entities.

    Supports:
    - Wikidata QID (Q458 for EU)
    - Internal org IDs
    - Registry IDs
    """

    tier = MatchTier.EXACT_CODE

    @property
    def name(self) -> str:
        return "org_exact_code"

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        text = ctx.text_norm
        evidence: list[CandidateEvidence] = []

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
                        match_tier=self.tier,
                    )
                )

        # Catch-all fallback when prioritized lookups miss
        if not evidence:
            hits = (
                _user_codes_as_typed(ctx)
                or [
                    hit
                    for hit in ctx.store.lookup_code_any(text)
                    if _matches_bare_text(*hit, ctx)
                ]
                or identifier_hits(ctx.query.raw_text, ctx.store)
                or retired_identifier_hits(ctx)
            )
            evidence = evidence_from_code_hits(
                hits,
                source_name=self.name,
                matched_value=ctx.query.raw_text,
                ctx=ctx,
            )

        emit_candidate_evidence(
            ctx.trace,
            self.name,
            evidence,
            query=text,
        )

        return evidence


def _user_codes_as_typed(ctx: GenerationContext) -> list[tuple[str, str]]:
    """Return the owners of a text with punctuation as a code in the caller's data.

    Each comes with its code system. Codes are stored with their punctuation, which
    the normalized text loses: "1.1" would find the code "11".
    """
    typed = " ".join(ctx.query.raw_text.casefold().split())
    if typed == ctx.text_norm:
        return []
    return [
        (entity_id, system)
        for entity_id, system in ctx.store.lookup_code_any(typed)
        if entity_id in ctx.store.lookup_user_code(system, typed)
    ]


def _matches_bare_text(entity_id: str, system: str, ctx: GenerationContext) -> bool:
    """Whether a code may match when the caller does not name its system.

    A shared code matches only on the record it belongs to. "807" is North
    Macedonia's ISO number and the code UNEP shares with the UN record, so it
    does not find UNEP. A code the caller added always matches.
    """
    shipped_code_matches = (
        system not in EXPLICIT_CODE_SYSTEMS
        and not shared_code_owners(ctx.store.get_entity(entity_id), system)
    )
    return shipped_code_matches or entity_id in ctx.store.lookup_user_code(
        system, ctx.text_norm
    )
