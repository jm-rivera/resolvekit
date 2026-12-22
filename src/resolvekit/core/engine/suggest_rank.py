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
from functools import lru_cache
from itertools import islice
from typing import TYPE_CHECKING, Final, Literal

from resolvekit.core.model.result import MatchClass
from resolvekit.core.util.normalization import fold_for_match, fold_with_offsets

if TYPE_CHECKING:
    from resolvekit.core.model.entity import EntityRecord
    from resolvekit.core.model.generation import GenerationContext
    from resolvekit.core.store.interface import EntityStore, SuggestEntity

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

_WORD_BREAK: Final = re.compile(r"[\W_]+")
_WORD: Final = re.compile(r"[^\W_]+")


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
        exact_match: True when the query equals the matched name in full,
            ignoring case, accents and punctuation.  Ranks ahead of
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
        literal_match: True when the matched name contains the query as typed,
            punctuation included. Always False when the query has none.
        _store: Store holding the entity, for the few callers that need the
            full record.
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
    literal_match: bool = False
    _store: EntityStore | None = field(default=None, repr=False, compare=False)

    @property
    def _record(self) -> EntityRecord | None:
        """The full record, read on demand because ranking does not need it."""
        return self._store.get_entity(self.entity_id) if self._store else None


# ---------------------------------------------------------------------------
# Cascade sort key
# ---------------------------------------------------------------------------


@lru_cache(maxsize=16_384)
def _folded(text: str) -> str:
    return text.casefold() if text.isascii() else fold_for_match(text)


@lru_cache(maxsize=16_384)
def match_text(text: str) -> str:
    """Fold *text* and put one space between words, as the FTS tokenizer splits them.

    "St. Louis" and "st louis" compare equal, as do "Guinea-Bissau" and
    "guinea bissau". Cached because successive keystrokes read the same names.
    """
    return _WORD_BREAK.sub(" ", _folded(text)).strip()


def typed_text(query_norm: str) -> str | None:
    """Return the folded query with its punctuation, or ``None`` if it has none.

    ``match_text`` turns "G-" into "g", so this tells "G-7" from "Germany".
    """
    folded = _folded(query_norm)
    return None if match_text(query_norm) == " ".join(folded.split()) else folded


def _is_typed(name: str, match_class: MatchClass, typed: str) -> bool:
    """Return whether folded *name* holds *typed* where *match_class* matched."""
    word_start = r"(?<![^\W_])" if typed[0].isalnum() else ""
    found = re.search(word_start + re.escape(typed), name)
    if found is None:
        return False
    # Only punctuation may come before the start of the name's first word.
    start = found.start()
    return (
        start == 0
        or match_class != MatchClass.EXACT_PREFIX
        or not match_text(name[:start])
    )


def match_text_with_offsets(text: str) -> tuple[str, list[int]]:
    """Return ``match_text(text)`` and each character's code-point index in *text*."""
    if text.isascii():
        folded, offsets = text.casefold(), list(range(len(text)))
    else:
        folded, offsets = fold_with_offsets(text)
    chars: list[str] = []
    kept: list[int] = []
    for word in _WORD.finditer(folded):
        if chars:
            chars.append(" ")
            kept.append(offsets[word.start() - 1])
        chars.extend(word.group())
        kept.extend(offsets[word.start() : word.end()])
    return "".join(chars), kept


def name_match(value_norm: str, query_text: str) -> tuple[MatchClass, bool] | None:
    """Classify a literal match against the name that supplied the evidence.

    Args:
        value_norm: Normalized name.
        query_text: Query already passed through ``match_text``.

    Returns:
        The match class and whether the query is the whole name, or ``None``.
    """
    if not query_text:
        return None
    text = match_text(value_norm)
    if text.startswith(query_text):
        return MatchClass.EXACT_PREFIX, text == query_text
    if f" {query_text}" in text:
        return MatchClass.TOKEN_PREFIX, False
    if query_text in text:
        return MatchClass.INFIX, False
    return None


def lexical_candidate(
    entity_id: str,
    entity: SuggestEntity,
    query_text: str,
    *,
    typed: str | None = None,
    pack_id: str | None,
    store: EntityStore,
) -> SuggestCandidate | None:
    """Return a candidate for the entity's best lexical match, or ``None``.

    ``typed`` is ``typed_text()`` of the same query.
    """
    best: tuple[tuple[int, bool, bool, int, int], MatchClass, NameRow] | None = None
    for row in entity.names:
        match = name_match(row[0], query_text)
        if match is None:
            continue
        match_class, exact = match
        class_rank = MATCH_CLASS_RANK[match_class]
        if best is not None and class_rank > best[0][0]:
            continue
        kind_rank = name_kind_rank(row[2], is_preferred=row[3])
        literal = (
            typed is not None
            and typed in (name := _folded(row[0]))
            and _is_typed(name, match_class, typed)
        )
        key = (
            class_rank,
            not literal,
            not exact,
            kind_rank,
            len(row[0]),
        )
        if best is None or key < best[0]:
            best = key, match_class, row
    if best is None:
        return None
    (_, not_literal, inexact, kind_rank, _), match_class, row = best
    return SuggestCandidate(
        entity_id=entity_id,
        match_class=match_class,
        exact_match=not inexact,
        typo_count=0,
        prominence=entity.prominence,
        name_kind_rank=kind_rank,
        matched_value_norm=row[0],
        match_score=None,
        pack_id=pack_id,
        entity_type=entity.entity_type,
        canonical_name=entity.canonical_name,
        matched_value=row[4],
        literal_match=not not_literal,
        _store=store,
    )


def sort_key(
    c: SuggestCandidate,
) -> tuple[int, int, int, int, float, int, int, str]:
    """Return an ascending 8-tuple sort key for *c*.

    Lower is better.  The tuple is:
    ``(match_class_rank, literal_match_rank, exact_match_rank, typo_count,
    -prominence, name_kind_rank, len(matched_value_norm), entity_id)``

    ``literal_match_rank`` puts names holding the typed punctuation ahead of
    names that match without it, so "G-" offers "G-7" before "Germany".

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
        0 if c.literal_match else 1,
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


@lru_cache(maxsize=256)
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
