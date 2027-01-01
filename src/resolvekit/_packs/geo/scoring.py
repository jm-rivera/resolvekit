"""Geo scorer with heuristic fallback and logistic regression."""

from __future__ import annotations

import math
from typing import override

from resolvekit._core.engine.interfaces import ScoreBand
from resolvekit._core.model import FeatureVector
from resolvekit._packs.geo.features import GeoFeaturesV1
from resolvekit._shared.scoring_base import PackScorer

# Tuned by internal testing.
EXACT_CODE_SCORE = 0.95
EXACT_NAME_SCORE = 0.90
FUZZY_BASE = 0.5
FUZZY_EDIT_SIM_BONUS = 0.35
FUZZY_TOKEN_SIM_BONUS = 0.1
FUZZY_MAX_SCORE = 0.89
FUZZY_LENGTH_DIVISOR = 6.0
# Above this fuzzy_edit_sim, the match is trusted regardless of query length
# (short country names like "Italy" / "Egypt" would otherwise be crushed).
FUZZY_TRUST_SIM = 0.85
# Minimum length before any length penalty. Queries at or above this are not penalized.
FUZZY_LENGTH_PENALTY_FLOOR = 4
# SymSpell gives about 0.75 at distance 1 and 0.6 at distance 2. A match reachable
# only at distance 2 is weaker (fictional "Latveria" as Latvia, against "Mexco" as
# Mexico), so its fuzzy bonus is scaled by norm / anchor. This widens the gap that
# the calibrator sees.
FUZZY_SYMSPELL_QUALITY_THRESHOLD = 0.7
FUZZY_SYMSPELL_QUALITY_ANCHOR = 0.75
# A spelling correction scores by similarity to the corrected text. Every wrong
# letter after the first cuts the bonus to this share, as the factor above does for
# two. Adding two missing letters to a query of up to six ("beli", "belize") is exempt.
CORRECTION_DECAY = 0.8
# The most a correction can score falls by this much with every wrong letter.
CORRECTION_CAP_STEP = 0.01
FTS_BASE = 0.4
FTS_BONUS = 0.4
FALLBACK_SCORE = 0.3
# A country's exact name behind a phrase such as "republic of". Below
# EXACT_NAME_SCORE, and high enough that every present-day country clears the
# 0.7 threshold after calibration and the prominence adjustment.
OPTIONAL_PHRASE_SCORE = 0.82
CONSTRAINT_FAIL_PENALTY = 0.05
HIERARCHY_TIEBREAK_FACTOR = 0.009  # must be < min inter-tier gap (0.01)
# A prominence of 1.0 or 0.0 moves a score up or down by half this factor (0.06).
# A dominant city or admin2 can then clear CITY_ADMIN_MIN_GAP (decision.py) over
# an obscure namesake. Equal prominence adds no gap, so the pair stays AMBIGUOUS.
PROMINENCE_TIEBREAK_FACTOR = 0.12

# Text of 4 to 10 characters in capitals may be an acronym. Groups such as NATO,
# ASEAN and OPEC can resolve, but a place that only resembles it must not win (NASA
# and the admin4 "Nasa", FIFA and a fuzzy match on the region IFAD). Regions on an
# inexact match, and cities and admin areas on any match except a code, are clamped
# to FALLBACK_SCORE, below the score threshold.
#
# Text that is the name of a city, an admin1, an admin2 or a well-known place is read as
# that name instead: the extractor leaves ``query_is_upper`` unset for it (see ``names_place``).
ACRONYM_GROUP_MIN_RANK = 0.80  # rank >= this is a group/union/country/continent
ACRONYM_REGION_RANK = 0.75  # rank in [0.75, 0.80) is a region/world_region
# The usual prominence of a city of a million people, which has 94 of the 434 Wikimedia
# pages of the country with the most (builder/sources/datacommons/geo/prominence.py).
WELL_KNOWN_PLACE_PROMINENCE = 94 / 434
ACRONYM_QUERY_MIN_LEN = 4
ACRONYM_QUERY_MAX_LEN = 10


def is_acronym_shaped(text: str) -> bool:
    """Whether *text* is 4 to 10 characters in capitals, with no full stop."""
    return (
        ACRONYM_QUERY_MIN_LEN <= len(text) <= ACRONYM_QUERY_MAX_LEN
        and text.isupper()
        and "." not in text
    )


class GeoScorer(PackScorer):
    """Scorer for geo entities.

    Supports:
    - Heuristic scoring (default)
    - Logistic regression (when model provided)
    """

    @override
    def _apply_heuristic(self, features: FeatureVector) -> float:
        if not isinstance(features, GeoFeaturesV1):
            raise TypeError(
                f"GeoScorer requires GeoFeaturesV1, got {type(features).__name__}"
            )
        # Tier 1: Exact matches
        if features.exact_code_hit:
            score = EXACT_CODE_SCORE
        elif features.exact_name_hit:
            score = EXACT_NAME_SCORE
            # An acronym that is also the name of a small place stays an acronym
            # (NASA and the admin4 "Nasa"). Exact codes are exempt.
            if self._is_acronym_admin_mismatch(features):
                score = FALLBACK_SCORE
        elif features.correction_edits is not None:
            score = self._correction_score(features, features.correction_edits)
            if self._is_acronym_admin_mismatch(features):
                score = FALLBACK_SCORE
        # Tier 2: Fuzzy matches (with query-length penalty)
        elif features.fuzzy_edit_sim is not None:
            length_factor = self._fuzzy_length_factor(
                features.query_len, features.fuzzy_edit_sim
            )
            sym_quality = self._symspell_quality_factor(features.symspell_edit_norm)
            base = FUZZY_BASE + (
                features.fuzzy_edit_sim
                * FUZZY_EDIT_SIM_BONUS
                * length_factor
                * sym_quality
            )
            if features.fuzzy_token_sim:
                base += features.fuzzy_token_sim * FUZZY_TOKEN_SIM_BONUS * sym_quality
            base = min(base, FUZZY_MAX_SCORE)
            score = self._apply_constraint_penalties(features, base)
            # Groups compete for bare acronyms. A fuzzy match below group rank ("FIFA" on IFAD) is clamped under the score threshold.
            if self._is_acronym_admin_mismatch(features):
                score = FALLBACK_SCORE
        # Tier 3: FTS
        elif features.fts_bm25_norm is not None:
            score = FTS_BASE + (features.fts_bm25_norm * FTS_BONUS)
            score = self._apply_constraint_penalties(features, score)
        else:
            score = FALLBACK_SCORE

        if features.optional_phrase_hit:
            score = max(score, OPTIONAL_PHRASE_SCORE)

        # Hierarchy tie-breaking: prefer more prominent entity types
        if features.hierarchy_rank is not None:
            score += features.hierarchy_rank * HIERARCHY_TIEBREAK_FACTOR

        if features.candidate_prominence is not None:
            score += (features.candidate_prominence - 0.5) * PROMINENCE_TIEBREAK_FACTOR

        return score

    def _is_acronym_admin_mismatch(self, features: GeoFeaturesV1) -> bool:
        """True when an acronym query matched a geo entity below group rank.

        Group entities (continent=1.0, continental_union=0.9, country=0.85,
        organization=0.80) always pass.  City (0.70) and admin1-5 (0.65-0.25)
        never do (NASA and the exact name of the admin4 "Nasa").  Region/world_region
        (0.75) is allowed on an exact name/code hit (a world-region acronym like
        MENA is a real target), and on a name with one wrong letter that has five
        letters or more, but suppressed on a fuzzy match ("FIFA" on the
        region IFAD).  ``query_is_upper`` is unset when the query is the name
        of a place ("DENVER"), so every candidate passes.
        """
        if not features.query_is_upper:
            return False
        if not (ACRONYM_QUERY_MIN_LEN <= features.query_len <= ACRONYM_QUERY_MAX_LEN):
            return False
        rank = features.hierarchy_rank
        if rank is None or rank >= ACRONYM_GROUP_MIN_RANK:
            return False
        if rank < ACRONYM_REGION_RANK:
            return True
        # Regions need an exact or corrected match.
        return not (
            features.exact_name_hit
            or features.exact_code_hit
            or features.corrected_name_hit
        )

    def _correction_score(self, features: GeoFeaturesV1, edits: int) -> float:
        """Score a spelling correction, always below an exact name.

        The similarity bonus and the cap both fall with every wrong letter.
        """
        similarity = features.correction_sim or 0.0
        bonus = similarity * (
            FUZZY_EDIT_SIM_BONUS
            * self._fuzzy_length_factor(features.query_len, similarity)
            + FUZZY_TOKEN_SIM_BONUS
        )
        if not (edits == 2 and features.completes_short_text):
            bonus *= CORRECTION_DECAY ** (edits - 1)
        cap = EXACT_NAME_SCORE - CORRECTION_CAP_STEP * edits
        return self._apply_constraint_penalties(features, min(FUZZY_BASE + bonus, cap))

    def _fuzzy_length_factor(self, query_len: int, fuzzy_edit_sim: float) -> float:
        if fuzzy_edit_sim >= FUZZY_TRUST_SIM:
            return 1.0
        length = max(query_len, 1)
        if length >= FUZZY_LENGTH_PENALTY_FLOOR:
            # Square-root ramp is gentler than linear; reaches 1.0 at len = divisor.
            return min(1.0, math.sqrt(length / FUZZY_LENGTH_DIVISOR))
        return length / FUZZY_LENGTH_DIVISOR

    def _symspell_quality_factor(self, symspell_edit_norm: float | None) -> float:
        if symspell_edit_norm is None:
            return 1.0
        if symspell_edit_norm >= FUZZY_SYMSPELL_QUALITY_THRESHOLD:
            return 1.0
        return min(1.0, symspell_edit_norm / FUZZY_SYMSPELL_QUALITY_ANCHOR)

    def _apply_constraint_penalties(
        self, features: GeoFeaturesV1, score: float
    ) -> float:
        """Apply small penalties when constraints explicitly fail."""
        if features.containment_pass is False:
            score -= CONSTRAINT_FAIL_PENALTY
        if features.type_pass is False:
            score -= CONSTRAINT_FAIL_PENALTY
        return max(score, FALLBACK_SCORE)

    @property
    @override
    def score_band(self) -> ScoreBand | None:
        # Suppress the band when a model or calibrator is present. Both already
        # produce probabilities, so band normalization would be redundant.
        if self._model is not None or self._calibrator is not None:
            return None
        return ScoreBand(
            high_floor=0.88,
            medium_floor=0.65,
            low_floor=0.40,
        )
