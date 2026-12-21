"""Cascade ranker and fuzzy pool helper for the suggest() autocomplete path.

All ranking state lives here — both ``PipelineRunner.suggest_prefix`` (single-pack)
and ``MultiPackRunner.suggest_prefix`` (cross-pack) sort the same ``SuggestCandidate``
struct with the same ``sort_key``, so there is one comparator with no per-pack
duplication.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import islice
from typing import TYPE_CHECKING, Final, Literal

from resolvekit.core.model.result import MatchClass
from resolvekit.core.util.normalization import fold_for_match

if TYPE_CHECKING:
    from resolvekit.core.model.entity import EntityRecord


if TYPE_CHECKING:
    from resolvekit.core.model.generation import GenerationContext

# ---------------------------------------------------------------------------
# Policy constants
# ---------------------------------------------------------------------------

# Fuzzy brute-force is only run when the materialized name count is at or
# below this ceiling.  Bundled tiers (countries + admin1 + regions +
# continental_unions, excluding denylist types) total ~20.5 k names;
# cities/admin2+ would push that past the latency budget.
FUZZY_AUTO_MAX_NAMES: Final[int] = 25_000

# Entity-type prefixes for which fuzzy ranking is unreliable even if the
# name count stays under FUZZY_AUTO_MAX_NAMES (absent/broken prominence makes
# fuzzy hits rank poorly in practice).
FUZZY_DENYLIST_PREFIXES: Final[frozenset[str]] = frozenset(
    {
        "geo.city",
        "geo.admin2",
        "geo.admin3",
        "geo.admin4",
        "geo.admin5",
    }
)

# Entity-type prefixes for which live prominence data exists.  The
# ``ranking_quality`` field reports ``"ranked"`` for these tiers regardless
# of whether a specific candidate carries a prominence value — the hint is
# tier-based, not per-candidate.
PROMINENCE_LIVE_TYPE_PREFIXES: Final[frozenset[str]] = frozenset(
    {
        "geo.country",
        # Region tiers carry containment-derived prominence (sum of member-
        # country prominence, normalized per tier). Continents and groups
        # have no presence data and are not enriched.
        "geo.subregion",
        "geo.region",
        "geo.continental_union",
        # City and all sub-country admin tiers carry live prominence in the
        # shipped remote packs (Wikidata sitelinks with DC population
        # fallback for admin3/admin4).
        "geo.city",
        "geo.admin1",
        "geo.admin2",
        "geo.admin3",
        "geo.admin4",
        "geo.admin5",
    }
)

# Prominence floor for the exact-match lift on prominence-ranked tiers. An
# exact full-name hit from a ranked tier below this floor loses its lift: an
# obscure place whose name merely coincides with the prefix ("Germ", a French
# commune) must not outrank a famous completion ("Germany"). Unranked tiers
# (orgs — no prominence data) always keep the lift, so typed acronyms ("UN",
# "NATO") still surface first.
EXACT_MATCH_MIN_PROMINENCE: Final[float] = 0.3

# Numeric rank for each MatchClass (lower = better).
MATCH_CLASS_RANK: Final[dict[MatchClass, int]] = {
    MatchClass.EXACT_PREFIX: 0,
    MatchClass.TOKEN_PREFIX: 1,
    MatchClass.INFIX: 2,
    MatchClass.FUZZY: 3,
}

# Name-kind rank: preferred/canonical > acronym/abbr > alias > other.
# Lower is better.
_NAME_KIND_RANK: Final[dict[str, int]] = {
    "canonical": 0,
    "preferred": 0,
    "acronym": 1,
    "abbr": 1,
    "alias": 2,
}
_NAME_KIND_RANK_DEFAULT: Final[int] = 3


# ---------------------------------------------------------------------------
# Working struct
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SuggestCandidate:
    """Intermediate working struct passed between suggest pipeline stages.

    This is NOT a public result — it is promoted to ``SuggestionResult`` by
    ``SuggestFlow``.  All fields must be set before sorting.

    Attributes:
        entity_id: Stable entity identifier.
        match_class: Best match class for this entity.
        exact_match: True when the query equals the matched name in full
            (``matched_value_norm == query_norm``).  Ranks ahead of
            prominence so that an entity whose complete short name the user
            typed (e.g. "EU", "NATO") surfaces before longer-named entities
            that merely *start with* those letters.
        typo_count: Damerau-Levenshtein distance between the query and the
            matched name (0 for non-fuzzy hits).
        prominence: Float in [0, 1]; absent → 0.0.
        name_kind_rank: 0 = preferred/canonical, 1 = acronym/abbr, 2 = alias,
            3 = other.
        matched_value_norm: Normalized form of the matched name string.
        match_score: Raw ``partial_ratio`` score (0-100) from RapidFuzz when
            ``match_class == FUZZY``; ``None`` otherwise.
        pack_id: Pack that produced this candidate.
        entity_type: Entity type string (e.g. ``"geo.country"``).
        canonical_name: Best display name for this entity.
        matched_value: Original-cased matched name string.
    """

    entity_id: str
    match_class: MatchClass
    exact_match: bool
    typo_count: int
    prominence: float
    name_kind_rank: int
    matched_value_norm: str
    match_score: float | None
    pack_id: str | None
    entity_type: str | None
    canonical_name: str | None
    matched_value: str
    _record: EntityRecord | None = field(default=None, repr=False, compare=False)


# ---------------------------------------------------------------------------
# Cascade sort key
# ---------------------------------------------------------------------------


def name_match(value_norm: str, folded_query: str) -> tuple[MatchClass, bool] | None:
    """Classify a literal match against the name that supplied the evidence."""
    folded = fold_for_match(value_norm)
    if folded.startswith(folded_query):
        return MatchClass.EXACT_PREFIX, folded == folded_query
    for match in re.finditer(re.escape(folded_query), folded):
        if not folded[match.start() - 1].isalnum():
            end = match.end()
            if end < len(folded) and folded[end].isalnum():
                return MatchClass.TOKEN_PREFIX, False
    if folded_query in folded:
        return MatchClass.INFIX, False
    return None


def sort_key(
    c: SuggestCandidate,
) -> tuple[int, int, int, float, int, int, str]:
    """Return an ascending 7-tuple sort key for *c*.

    Lower is better.  The tuple is:
    ``(match_class_rank, exact_match_rank, typo_count, -prominence,
    name_kind_rank, len(matched_value_norm), entity_id)``

    ``exact_match_rank`` is 0 when the user's query equals the matched name in
    full (``exact_match=True``) and 1 otherwise.  This lifts entities whose
    complete short name was typed (e.g. "EU", "NATO") above longer-named
    entities that merely *start with* those letters — with one exception:
    a candidate from a prominence-ranked tier whose prominence falls below
    ``EXACT_MATCH_MIN_PROMINENCE`` loses the lift, so an obscure place whose
    full name coincides with the prefix ("Germ") cannot outrank a famous
    completion ("Germany"). Unranked tiers always keep the lift.

    The final ``entity_id`` field gives a total order so that equal inputs
    always produce the same sequence.
    """
    exact_lift = c.exact_match and (
        ranking_quality(c.entity_type) == "unranked"
        or c.prominence >= EXACT_MATCH_MIN_PROMINENCE
    )
    return (
        MATCH_CLASS_RANK[c.match_class],
        0 if exact_lift else 1,
        c.typo_count,
        -c.prominence,
        c.name_kind_rank,
        len(c.matched_value_norm),
        c.entity_id,
    )


# ---------------------------------------------------------------------------
# ranking_quality derivation
# ---------------------------------------------------------------------------


def ranking_quality(entity_type: str | None) -> Literal["ranked", "unranked"]:
    """Return ``"ranked"`` when the entity_type belongs to a tier with live prominence.

    The check is tier-based (prefix match against
    ``PROMINENCE_LIVE_TYPE_PREFIXES``), not per-candidate — a country with no
    stored prominence value still returns ``"ranked"`` because the tier has
    coverage.

    Args:
        entity_type: Entity type string (e.g. ``"geo.country"``), or ``None``.

    Returns:
        ``"ranked"`` or ``"unranked"``.
    """
    if entity_type is None:
        return "unranked"
    for prefix in PROMINENCE_LIVE_TYPE_PREFIXES:
        if entity_type == prefix or entity_type.startswith(f"{prefix}."):
            return "ranked"
    return "unranked"


# ---------------------------------------------------------------------------
# name_kind_rank helper
# ---------------------------------------------------------------------------


def name_kind_rank(name_kind: str, *, is_preferred: bool) -> int:
    """Map a name record's kind and preferred flag to a numeric rank.

    Args:
        name_kind: Name kind string (e.g. ``"canonical"``, ``"alias"``).
        is_preferred: Whether the name record carries ``is_preferred=True``.

    Returns:
        0 for preferred/canonical, 1 for acronym/abbr, 2 for alias,
        3 for everything else.
    """
    if is_preferred:
        return 0
    return _NAME_KIND_RANK.get(name_kind, _NAME_KIND_RANK_DEFAULT)


# ---------------------------------------------------------------------------
# Fuzzy candidate pool
# ---------------------------------------------------------------------------


type NameRow = tuple[str, str, str, bool, str]


def collect_fuzzy_names(
    rows: Iterator[NameRow],
    limit: int | None,
) -> list[NameRow] | None:
    """Return all eligible names, or None as soon as the cap is exceeded."""
    try:
        if limit is None:
            return list(rows)
        names = list(islice(rows, limit + 1))
        return names if len(names) <= limit else None
    finally:
        # A partially consumed SQLite generator still holds a pool connection.
        if (close := getattr(rows, "close", None)) is not None:
            close()


def fuzzy_candidates(
    query_norm: str,
    names: list[NameRow],
    *,
    top_k: int,
    choices: list[str] | None = None,
    scope: GenerationContext | None = None,
) -> list[SuggestCandidate]:
    """Run brute-force RapidFuzz over a pre-materialized name list.

    Uses ``fuzz.partial_ratio`` with ``score_cutoff=70`` for the candidate
    pool (gives the C++ early-exit), then ``DamerauLevenshtein.distance`` for
    the ``typo_count`` cascade key on the surviving pool.

    ``fuzzy_pool = min(max(top_k * 5, 50), 500)`` controls how many raw fuzzy
    hits are collected before deduplication back in the caller.

    Args:
        query_norm: Normalized query string.
        names: List of ``(value_norm, entity_id, name_kind, is_preferred,
            value)`` 5-tuples — typically the memoized output of
            ``store.iter_suggest_names()``.
        top_k: Number of results the caller ultimately wants.
        choices: Optional pre-extracted list of ``value_norm`` strings
            (``[row[0] for row in names]``).  When provided, the per-call
            list comprehension is skipped — callers that memoize the name list
            should also memoize and pass ``choices`` to avoid a 25k-string
            rebuild on every query.  When ``None`` (default), the list is
            built from ``names`` as before (backward-compatible).

    Returns:
        List of ``SuggestCandidate`` objects (one per distinct matched name row,
        not deduped by entity_id — the caller handles that).  ``pack_id``,
        ``entity_type``, ``canonical_name``, and ``prominence`` are left at
        sentinel values (``None`` / 0.0) and filled in by the caller once the
        entity is fetched.
    """
    if not query_norm or not names:
        return []

    from rapidfuzz import fuzz, process
    from rapidfuzz.distance import DamerauLevenshtein

    max_pool = 500
    fuzzy_pool = min(max(top_k * 5, 50), max_pool)

    # Use caller-supplied choices when available to avoid a per-call rebuild.
    if choices is None:
        choices = [row[0] for row in names]

    raw_hits = process.extract(
        query_norm,
        choices,
        scorer=fuzz.partial_ratio,
        score_cutoff=70,
        limit=fuzzy_pool if scope is None else max_pool + 1,
    )
    # raw_hits: list of (matched_string, score, index)

    # Guard against spurious short-substring hits (e.g. 2-3 char ISO-code rows
    # that score 100 because they are a substring of the query string).
    # Require the candidate's value_norm to be at least half the query length,
    # so short codes don't flood the fuzzy pool budget.
    min_candidate_len = max(1, len(query_norm) // 2)

    if scope is not None:
        overflow = len(raw_hits) > max_pool
        page = [hit for hit in raw_hits[:max_pool] if len(hit[0]) >= min_candidate_len]
        eligible = set(scope.retain_eligible([names[idx][1] for _, _, idx in page]))
        raw_hits = [hit for hit in page if names[hit[2]][1] in eligible][:fuzzy_pool]
        if overflow and len(raw_hits) < fuzzy_pool:
            scope.mark_incomplete()

    candidates: list[SuggestCandidate] = []
    for matched_norm, score, idx in raw_hits:
        if len(matched_norm) < min_candidate_len:
            continue
        value_norm, entity_id, nk, is_pref, value = names[idx]
        typo = DamerauLevenshtein.distance(query_norm, matched_norm)
        candidates.append(
            SuggestCandidate(
                entity_id=entity_id,
                match_class=MatchClass.FUZZY,
                exact_match=value_norm == query_norm,
                typo_count=typo,
                prominence=0.0,
                name_kind_rank=name_kind_rank(nk, is_preferred=is_pref),
                matched_value_norm=value_norm,
                match_score=float(score),
                pack_id=None,
                entity_type=None,
                canonical_name=None,
                matched_value=value,
            )
        )

    return candidates
