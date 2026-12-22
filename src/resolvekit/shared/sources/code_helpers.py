"""Shared helpers for exact code sources."""

from resolvekit.core.model import CandidateEvidence, GenerationContext, MatchTier

# The shipped modules hold publisher codes in these systems that are also
# countries, agencies or common words ("COM", "948"). Their shipped rows
# resolve only when the caller names the system; user data in the same
# systems still matches bare text.
EXPLICIT_CODE_SYSTEMS = frozenset({"wb:ids:counterpart", "fec:party", "elstat"})


def evidence_from_code_hits(
    hits: list[tuple[str, str]],
    source_name: str,
    matched_value: str,
    budget: int,
    match_tier: MatchTier | None = None,
    *,
    context: GenerationContext | None = None,
) -> list[CandidateEvidence]:
    """Build CandidateEvidence from lookup_code_any results.

    Args:
        hits: (entity_id, system) pairs from store.lookup_code_any
        source_name: Name of the calling source
        matched_value: Display value for the match (typically raw user input)
        budget: Max candidates to return
        match_tier: Tier to stamp on each evidence record (stamped from the
            source's reason_code at the call site).
    """
    if context is None:
        hits = hits[:budget]
    else:
        eligible = set(
            context.limit_exact(context.retain_eligible(eid for eid, _ in hits))
        )
        hits = [(eid, system) for eid, system in hits if eid in eligible]
    return [
        CandidateEvidence(
            entity_id=eid,
            source_name=source_name,
            raw_score=1.0,
            rank=i + 1,
            matched_field=f"code.{system}",
            matched_value=matched_value,
            match_tier=match_tier,
        )
        for i, (eid, system) in enumerate(hits)
    ]
