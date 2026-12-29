"""Shared helpers for exact code sources."""

from resolvekit.core.model import CandidateEvidence, GenerationContext, MatchTier
from resolvekit.core.store import EntityStore

# The shipped modules hold publisher codes in these systems that are also
# countries, agencies or common words: "807" is North Macedonia's ISO number and
# UNEP's donor code. Their shipped rows resolve only when the caller names the
# system; user data in the same systems still matches bare text.
EXPLICIT_CODE_SYSTEMS = frozenset(
    {"oecd:provider", "wb:ids:counterpart", "fec:party", "elstat"}
)


def identifier_hits(text: str, store: EntityStore) -> list[tuple[str, str]]:
    """Return the records with *text* as an identifier, and its code system.

    Name normalization removes the punctuation of identifiers such as
    ``dc/s/WorldBank``, so they are looked up as typed.
    """
    identifier = text.strip().lower()
    for system in ("dcid", "undata"):
        if owners := store.lookup_code(system, identifier):
            return [(entity_id, system) for entity_id in owners]
    return []


def retired_identifier_hits(ctx: GenerationContext) -> list[tuple[str, str]]:
    """Return the record that replaced the one with the query as its Data Commons ID."""
    identifier = ctx.query.raw_text.strip().lower()
    return [
        (entity_id, "dcid") for entity_id in ctx._replaced_owners("dcid", identifier)
    ]


def evidence_from_code_hits(
    hits: list[tuple[str, str]],
    source_name: str,
    matched_value: str,
    budget: int,
    *,
    context: GenerationContext | None = None,
) -> list[CandidateEvidence]:
    """Build CandidateEvidence from lookup_code_any results.

    Args:
        hits: (entity_id, system) pairs from store.lookup_code_any
        source_name: Name of the calling source
        matched_value: Display value for the match (typically raw user input)
        budget: Max candidates to return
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
            match_tier=MatchTier.EXACT_CODE,
        )
        for i, (eid, system) in enumerate(hits)
    ]
