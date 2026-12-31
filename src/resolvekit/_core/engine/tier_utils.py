"""Tier-rank helpers and candidate-summary builder for the resolution pipeline.

These utilities are consumed by sources (to decide when to skip), by the
decision policy (to build candidate summaries), and by the pipeline runner
(to check for cut-off evidence). Sources can import them without the runner.
"""

import unicodedata
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import NamedTuple

from rapidfuzz.distance import OSA

from resolvekit._core.model import (
    Candidate,
    CandidateEvidence,
    CandidateEvidenceSummary,
    CandidateSummary,
    MatchTier,
    ResolutionResult,
)
from resolvekit._core.util.name_words import as_written_in, other_word
from resolvekit._core.util.normalization import without_accents

MATCH_TIER_PRIORITY: dict[MatchTier, int] = {
    MatchTier.EXACT_CODE: 5,
    MatchTier.EXACT_NAME: 4,
    MatchTier.ACRONYM: 3,
    MatchTier.FTS: 2,
    MatchTier.FUZZY: 1,
    # Below full-text search, so that a suggestion never counts as evidence for
    # the text as typed and never reaches ``min_tier``.
    MatchTier.SUGGESTED: 1,
    MatchTier.FALLBACK: 0,
}

EXACT_TIERS = frozenset({MatchTier.EXACT_CODE, MatchTier.EXACT_NAME})

# Tiers that name an entity by its own code, name or acronym, as typed.
LITERAL_TIERS = EXACT_TIERS | {MatchTier.ACRONYM}

SEARCH_TIERS = frozenset({MatchTier.FTS, MatchTier.FUZZY, MatchTier.FALLBACK})


def match_tier_rank(tier: MatchTier | None) -> int:
    """Return an ordinal rank for match tiers."""
    if tier is None:
        return -1
    return MATCH_TIER_PRIORITY[tier]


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


def truncation_blocks_decision(
    truncated: MatchTier,
    leading: MatchTier | None,
    *,
    ranked_by_score: bool = False,
    corrected: bool = False,
) -> bool:
    """Whether evidence cut off at one tier could overturn the leading match.

    Unseen exact evidence always could. Weaker unseen evidence cannot overturn
    a match from a stronger tier. The exception is a list ranked by score, as
    within one pack: full-text and fuzzy scores overlap there, so unseen fuzzy
    evidence could still beat a full-text match. *corrected* says that the
    leading match rests on a spelling correction.
    """
    if truncated in EXACT_TIERS:
        return True
    if ranked_by_score:
        truncated = max(truncated, MatchTier.FTS, key=match_tier_rank)
    return match_strength(leading, corrected=corrected) <= match_tier_rank(truncated)


def derive_candidate_match_tier(candidate: Candidate) -> MatchTier:
    """Return the strongest tier of a candidate's evidence.

    Corrected evidence counts only when the candidate rests on a correction.
    """
    best_tier = MatchTier.FALLBACK
    corrected = is_spelling_correction(candidate)
    for evidence in candidate.sources:
        if _wrong_letters(evidence) and not corrected:
            continue
        tier = evidence.match_tier
        if match_tier_rank(tier) > match_tier_rank(best_tier):
            best_tier = tier
    return best_tier


def one_entity_named(found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
    """Return whether exactly one entity in *found* has exact-name evidence."""
    named = (
        any(ev.match_tier == MatchTier.EXACT_NAME for ev in evidence)
        for evidence in found.values()
    )
    return sum(named) == 1


class SpellingCorrection(NamedTuple):
    """The closest corrections that found a candidate.

    Attributes:
        edits: Number of letters changed.
        texts: The query after correction, for each correction of that many letters.
    """

    edits: int
    texts: tuple[str, ...]

    @property
    def similarity(self) -> float:
        """One less the edits per letter of the corrected text, from 0 to 1.

        For one name it falls with every edit, whichever kind of edit it is.
        """
        longest = max(map(len, self.texts), default=0)
        return max(0.0, 1.0 - self.edits / max(longest, 1))


# Signal that marks evidence found by correcting the query. Its value is the
# number of letters changed.
SPELLING_EDITS_SIGNAL = "symspell_edit_distance"
# Signal of a correction. It is 1 if every word of the query is a word of some stored
# name, so that the query may be another name: "Red Skirt" beside "Red Shirt" and
# "Blue Skirt".
NO_MISSPELT_WORD_SIGNAL = "no_misspelt_word"


def _wrong_letters(evidence: CandidateEvidence) -> int:
    return int(evidence.signals.get(SPELLING_EDITS_SIGNAL, 0))


def spelling_correction(candidate: Candidate) -> SpellingCorrection | None:
    """Return the correction a candidate rests on, or None if it rests on none.

    A candidate rests on a correction when nothing found it for the text as
    typed. Full-text search finds only names that hold every typed word, or that
    begin with the typed text, so its hits are not misspelt. "Guinea Bissau" is
    one, though the stored name has a hyphen. Fuzzy evidence that is not a
    correction only compares names of a candidate that another source found, so
    it does not count.
    """
    texts: dict[int, list[str]] = {}
    for evidence in candidate.sources:
        if edits := _wrong_letters(evidence):
            texts.setdefault(edits, []).append(evidence.matched_value or "")
            continue
        if match_tier_rank(evidence.match_tier) >= match_tier_rank(MatchTier.FTS):
            return None
    if not texts:
        return None
    closest = min(texts)
    return SpellingCorrection(closest, tuple(dict.fromkeys(texts[closest])))


def is_spelling_correction(candidate: Candidate) -> bool:
    """Return whether a candidate rests on a spelling correction."""
    return spelling_correction(candidate) is not None


def only_lacks_letters(text: str, name: str) -> bool:
    """Tell whether adding letters to *text*, and no other change, gives *name*."""
    rest = iter(name)
    return all(char in rest for char in text)


# Fewest letters of typed text in which one and two wrong letters are accepted.
ONE_EDIT_LETTERS = 5
_TWO_EDIT_LETTERS = 9


def _letters_and_digits(text: str) -> str:
    """Return *text* without accents, spaces and punctuation."""
    return "".join(
        char for char in without_accents(text) if unicodedata.category(char)[0] in "LMN"
    )


@lru_cache(maxsize=16)
def _typed_forms(typed: str) -> tuple[int, str]:
    """Return the letter count of *typed* and its letters and digits.

    Cached because every candidate of one query is compared with the same text.
    """
    letters = sum(unicodedata.category(char)[0] in "LM" for char in typed)
    return letters, _letters_and_digits(typed)


def is_weak_correction(typed: str, candidate: Candidate) -> bool:
    """Return whether *candidate* corrects more letters than *typed* allows.

    One wrong letter is accepted in a text of five letters or more, and two in a
    text of nine or more. A missing letter is a wrong one, so "male" is not Malta.
    Swapping two neighbouring letters counts as one. Accents, spaces and punctuation
    are not letters, also in letters such as "ł". The length is the number of letters
    and combining marks in the whole of *typed*, the normalized query, without digits.

    Each word has a limit of its own, which ``other_word`` holds. "KBC" with two
    wrong letters is not "KfW". A known abbreviation has no wrong letters: "Saint" is
    "St".
    """
    if not is_spelling_correction(candidate):
        return False
    letters, compared = _typed_forms(typed)
    allowed = (letters >= ONE_EDIT_LETTERS) + (letters >= _TWO_EDIT_LETTERS)
    for evidence in candidate.sources:
        if edits := _wrong_letters(evidence):
            name = evidence.matched_value or ""
            letters_of_name = _letters_and_digits(name)
            if (
                edits <= allowed
                or OSA.distance(compared, letters_of_name) <= allowed
                or OSA.distance(
                    _letters_and_digits(as_written_in(typed, name)), letters_of_name
                )
                <= allowed
            ) and other_word(typed, name) is None:
                return False
    return True


def adds_word(typed: str, candidate: Candidate) -> bool:
    """Return whether *typed* has more words than the names it was corrected to."""
    others = [
        other_word(typed, evidence.matched_value or "")
        for evidence in candidate.sources
        if _wrong_letters(evidence)
    ]
    return None not in others and "added" in others


def candidate_reported_tier(candidate: Candidate) -> MatchTier:
    """Return the tier shown to callers for *candidate*."""
    corrected = is_spelling_correction(candidate)
    return MatchTier.FUZZY if corrected else derive_candidate_match_tier(candidate)


def deciding_evidence(candidate: Candidate) -> CandidateEvidence | None:
    """Return the evidence that the candidate's match rests on.

    That is the best score in the strongest tier, among the corrections when the
    match rests on a spelling correction and among the other evidence when it does
    not. A fuzzy score decides only when nothing else found the candidate.
    """
    corrected = is_spelling_correction(candidate)

    def strength(evidence: CandidateEvidence) -> tuple[bool, bool, int, float]:
        return (
            bool(_wrong_letters(evidence)) == corrected,
            evidence.match_tier is not MatchTier.FUZZY,
            match_tier_rank(evidence.match_tier),
            evidence.raw_score or 0.0,
        )

    return max(candidate.sources, key=strength, default=None)


def is_exact(match: ResolutionResult | CandidateSummary) -> bool:
    """Whether the query as typed is a code or name of the match."""
    return match.match_tier in EXACT_TIERS and not match.is_spelling_correction


def is_literal_exact(candidate: Candidate) -> bool:
    """Return whether the query as typed is a code or name of the candidate."""
    return candidate_reported_tier(candidate) in EXACT_TIERS


def sole_exact_match(candidates: Sequence[Candidate]) -> Candidate | None:
    """Return the one exact match among *candidates* when all others are search hits."""
    tiers = [derive_candidate_match_tier(c) for c in candidates]
    exact = [
        c for c, tier in zip(candidates, tiers, strict=True) if tier in EXACT_TIERS
    ]
    searched = sum(tier in SEARCH_TIERS for tier in tiers)
    if len(exact) != 1 or searched != len(candidates) - 1:
        return None
    return exact[0]


def build_candidate_summary(
    candidate: Candidate,
    max_evidence: int = 3,
    max_features: int = 5,
) -> CandidateSummary:
    """Build a CandidateSummary with evidence and features from a full Candidate."""
    corrected = is_spelling_correction(candidate)
    sorted_evidence = sorted(
        candidate.sources, key=lambda e: e.raw_score or 0.0, reverse=True
    )
    top_evidence = [
        CandidateEvidenceSummary(
            source_name=ev.source_name,
            matched_field=ev.matched_field or "",
            matched_value=ev.matched_value,
        )
        for ev in sorted_evidence[:max_evidence]
    ]

    key_features: dict[str, float | bool | None] = {}
    if candidate.features is not None:
        feat_dict = candidate.features.to_dict()
        for k, v in feat_dict.items():
            if k == "schema_version" or v is None:
                continue
            if k.startswith("query_"):
                continue  # Skip query-level features (redundant)
            if isinstance(v, float | int | bool):
                key_features[k] = v
            if len(key_features) >= max_features:
                break

    return CandidateSummary(
        entity_id=candidate.entity_id,
        score=candidate.scores.calibrated_score,
        match_tier=candidate_reported_tier(candidate),
        top_evidence=tuple(top_evidence),
        key_features=key_features,
        is_spelling_correction=corrected,
    )


DEFAULT_FALLBACK_SCORE = 0.5
DEFAULT_BUDGET = 50
DEFAULT_TOP_K_RESULTS = 5

# Maximum candidates a result can carry.
MAX_RESULT_CANDIDATES = 10


__all__ = [
    "DEFAULT_BUDGET",
    "DEFAULT_FALLBACK_SCORE",
    "DEFAULT_TOP_K_RESULTS",
    "EXACT_TIERS",
    "LITERAL_TIERS",
    "MATCH_TIER_PRIORITY",
    "MAX_RESULT_CANDIDATES",
    "NO_MISSPELT_WORD_SIGNAL",
    "ONE_EDIT_LETTERS",
    "SEARCH_TIERS",
    "SPELLING_EDITS_SIGNAL",
    "SpellingCorrection",
    "build_candidate_summary",
    "candidate_reported_tier",
    "deciding_evidence",
    "derive_candidate_match_tier",
    "is_exact",
    "is_literal_exact",
    "is_spelling_correction",
    "is_weak_correction",
    "match_strength",
    "match_tier_rank",
    "one_entity_named",
    "only_lacks_letters",
    "reported_tier",
    "sole_exact_match",
    "spelling_correction",
    "truncation_blocks_decision",
]
