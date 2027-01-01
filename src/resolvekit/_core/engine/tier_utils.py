"""Compare matches by their tier, and summarize candidates."""

from resolvekit._core.model import (
    Candidate,
    CandidateEvidence,
    CandidateEvidenceSummary,
    CandidateSummary,
    MatchTier,
    ResolutionResult,
)

_PRIORITY: dict[MatchTier, int] = {
    MatchTier.EXACT_CODE: 5,
    MatchTier.EXACT_NAME: 4,
    MatchTier.ACRONYM: 3,
    MatchTier.FTS: 2,
    MatchTier.FUZZY: 1,
    # Below a part of a name, so that a suggestion never counts as evidence for
    # the text as typed and never reaches ``min_tier``.
    MatchTier.SUGGESTED: 1,
    MatchTier.FALLBACK: 0,
}

EXACT_TIERS = frozenset({MatchTier.EXACT_CODE, MatchTier.EXACT_NAME})

# Tiers that name an entity by its own code, name or acronym, as typed.
LITERAL_TIERS = EXACT_TIERS | {MatchTier.ACRONYM}

# The signal of a match by another spelling. Its value is the number of letters changed.
SPELLING_EDITS_SIGNAL = "spelling_edits"

# Maximum candidates a result can carry.
MAX_RESULT_CANDIDATES = 10

# Most pieces of evidence in the summary of a candidate.
_MAX_EVIDENCE = 3


def match_tier_rank(tier: MatchTier | None) -> int:
    """Return an ordinal rank for match tiers."""
    if tier is None:
        return -1
    return _PRIORITY[tier]


def match_strength(tier: MatchTier | None, *, corrected: bool) -> int:
    """Rank a match by its reported tier for comparison across packs.

    A spelling correction ranks with full-text search in every pack, so score
    decides between the two. Any code, name or acronym as typed is stronger.
    """
    return match_tier_rank(MatchTier.FTS if corrected else tier)


def reported_tier(tier: MatchTier | None, *, corrected: bool) -> MatchTier | None:
    """Return the tier shown to callers for evidence of *tier*.

    A match that rests on a spelling correction is fuzzy, because the text as
    typed is not a name of the entity.
    """
    return MatchTier.FUZZY if corrected else tier


def is_spelling_correction(candidate: Candidate) -> bool:
    """Return whether only another spelling of the text is a name of the candidate."""
    return any(SPELLING_EDITS_SIGNAL in one.signals for one in candidate.sources) and (
        all(
            match_tier_rank(one.match_tier) < match_tier_rank(MatchTier.FTS)
            for one in candidate.sources
        )
    )


def deciding_evidence(candidate: Candidate) -> CandidateEvidence:
    """Return the evidence that the candidate's match rests on, the strongest."""
    corrected = is_spelling_correction(candidate)
    return max(
        candidate.sources,
        key=lambda one: (
            (SPELLING_EDITS_SIGNAL in one.signals) == corrected,
            match_tier_rank(one.match_tier),
            one.raw_score or 0.0,
        ),
    )


def is_exact(match: ResolutionResult | CandidateSummary) -> bool:
    """Whether the query as typed is a code or name of the match."""
    return match.match_tier in EXACT_TIERS and not match.is_spelling_correction


def build_candidate_summary(candidate: Candidate) -> CandidateSummary:
    """Return what a result says of *candidate*."""
    corrected = is_spelling_correction(candidate)
    evidence = sorted(candidate.sources, key=lambda e: e.raw_score or 0.0, reverse=True)
    return CandidateSummary(
        entity_id=candidate.entity_id,
        score=candidate.scores.calibrated_score,
        match_tier=reported_tier(
            deciding_evidence(candidate).match_tier, corrected=corrected
        ),
        top_evidence=tuple(
            CandidateEvidenceSummary(
                source_name=one.source_name,
                matched_field=one.matched_field or "",
                matched_value=one.matched_value,
            )
            for one in evidence[:_MAX_EVIDENCE]
        ),
        is_spelling_correction=corrected,
    )
