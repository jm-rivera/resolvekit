"""Cascade ranker and fuzzy pool helper for the suggest() autocomplete path.

All ranking state lives here — both ``PipelineRunner.suggest_prefix`` (single-pack)
and ``MultiPackRunner.suggest_prefix`` (cross-pack) sort the same ``SuggestCandidate``
struct with the same ``sort_key``, so there is one comparator with no per-pack
duplication.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import accumulate, chain, compress, islice, pairwise, repeat
from typing import TYPE_CHECKING, Final, Literal, NamedTuple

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


# partial_ratio cutoff, as a percentage. The integer bounds below encode the
# same 0.7: a query of ``m`` characters scores 2 * common / (m + w) against a
# window of ``w`` characters. Windows hold ``m`` characters, or fewer where they
# touch the start or the end of the name.
_FUZZY_SCORE_CUTOFF: Final[int] = 70

# Up to this query length the edit filter bounds dropped and extra characters
# separately. That lets fewer names through but costs more for each character.
_SPLIT_EDITS_MAX_LEN: Final[int] = 7

# Longer queries are cut into pieces of about this length, because the cost of
# the edit filter grows with the square of the piece length.
_PIECE_LEN: Final[int] = 8

# Enough for the letters, digits and repeats that real queries use. A text mask
# takes one bit per character of the pool, a count mask one bit per name.
_TEXT_MASKS_MAX: Final[int] = 64
_COUNT_MASKS_MAX: Final[int] = 256
_EDGE_MASKS_MAX: Final[int] = 16

_DIGITS_TO_FLAGS: Final = bytes.maketrans(b"01", b"\0\1")


def _flags(names: int, total: int) -> bytes:
    """Return the *total* bits of *names* as one 0 or 1 byte each."""
    return f"{names:0{total}b}".encode().translate(_DIGITS_TO_FLAGS)


def _min_common(length: int) -> int:
    """Return the fewest shared characters that can reach the cutoff.

    *length* is that of the shorter string. The best case is a window holding
    only shared characters: 2 * common / (length + common) >= 0.7.
    """
    return -(-7 * length // 13)


@lru_cache(maxsize=256)
def _max_edits(length: int) -> int:
    """Return the most insertions and deletions that can reach the cutoff.

    Covers windows of 1 to *length* characters.
    """
    best = 0
    for total in range(length + 1, 2 * length + 1):
        common = -(-7 * total // 20)
        if common <= total - length:
            best = max(best, total - 2 * common)
    return best


@lru_cache(maxsize=_SPLIT_EDITS_MAX_LEN)
def _max_extras(length: int) -> tuple[int, ...]:
    """Return the most extra characters that can reach the cutoff.

    Item ``dropped`` applies to windows that lack that many query characters.
    """
    extras: list[int] = []
    for dropped in range(length):
        common = length - dropped
        # The longest window that ``common`` characters can carry.
        window = min(20 * common // 7 - length, length)
        if window < common:
            break
        extras.append(window - common)
    # A match with fewer dropped characters is on the way to one with more.
    return tuple(max(extras[dropped:]) for dropped in range(len(extras)))


class FuzzyNameIndex:
    """Finds the ``partial_ratio`` matches of a query without scoring every name.

    ``extract()`` returns exactly what ``process.extract`` returns over all
    choices. It scores each distinct string once, and only the strings that two
    filters let through. Neither filter can reject a string that reaches the
    cutoff:

    - Count: the strings must share enough characters.
    - Edits: for names longer than the query, some part of the name must be
      within a few insertions and deletions of the query. This runs over all
      names at once, as bit operations on integers with one bit per character of
      the concatenated names.

    Safe to share between threads, because only the bounded mask caches change.
    """

    def __init__(self, choices: list[str]) -> None:
        self._choices = choices
        rows: dict[str, list[int]] = {}
        for row, choice in enumerate(choices):
            rows.setdefault(choice, []).append(row)
        self._duplicates = {name: at for name, at in rows.items() if len(at) > 1}
        # Shortest first, so the names longer than a query are the low bits.
        self._names = sorted(rows, key=len)
        self._first_rows = [rows[name][0] for name in self._names]
        self._lengths = [len(name) for name in self._names]

        text = "".join([f"{name}\0" for name in self._names])
        self._text = text + "\0" * (-len(text) % 64)
        sizes = [length + 1 for length in self._lengths]
        self._starts = [0, *accumulate(sizes)]
        # The name holding the first character of each byte of a text mask.
        owners = chain.from_iterable(map(repeat, range(len(sizes)), sizes))
        self._byte_names = list(islice(owners, 0, None, 8))
        # Matches near the end can run on into the padding.
        missing = len(self._text) // 8 + 1 - len(self._byte_names)
        self._byte_names += [len(sizes) - 1] * missing

        self._text_mask = lru_cache(maxsize=_TEXT_MASKS_MAX)(self._build_text_mask)
        self._edge_mask = lru_cache(maxsize=_EDGE_MASKS_MAX)(self._build_edge_mask)
        self._count_mask = lru_cache(maxsize=_COUNT_MASKS_MAX)(self._build_count_mask)

    def _build_text_mask(self, char: str) -> int:
        """Return the positions of *char* in the text, first position highest."""
        gaps = ["0" * len(part) for part in self._text.split(char)]
        return int("1".join(gaps), 2)

    def _build_edge_mask(self, length: int) -> int:
        """Return where a window shorter than *length* can end.

        That is in the first ``length - 1`` characters of a name or on its last.
        Covers the names longer than *length*.
        """
        longer = bisect_right(self._lengths, length)
        near_start = "1" * (length - 1)
        edges = [
            f"{near_start}{'0' * (size - length)}10" for size in self._lengths[longer:]
        ]
        padding = "0" * (len(self._text) - self._starts[-1])
        return int("0" + "".join(edges) + padding, 2)

    def _build_count_mask(self, char: str, count: int) -> int:
        """Return the names holding *char* at least *count* times."""
        if count == 1:
            bits = ["1" if char in name else "0" for name in self._names]
        else:
            bits = ["1" if name.count(char) >= count else "0" for name in self._names]
        return int("".join(bits), 2)

    def extract(self, query: str, limit: int) -> list[tuple[str, float, int]]:
        """Return the best *limit* ``(choice, score, row)`` hits.

        Ordered by descending score, then by row.
        """
        if not query or not self._names:
            return []
        choices, first_rows = self._choices, self._first_rows
        # In row order, so that equal scores are cut where a full scan cuts them.
        rows = sorted([first_rows[name] for name in self._survivors(query)])
        if len(query) <= 2:
            # One character out of two scores 67 at best, so only 100 is left.
            contained = (
                (name, 100.0, at)
                for at, name in enumerate(map(choices.__getitem__, rows))
                if query in name or (name and name in query)
            )
            hits = list(islice(contained, limit))
        else:
            from rapidfuzz import fuzz, process

            hits = process.extract(
                query,
                [choices[row] for row in rows],
                scorer=fuzz.partial_ratio,
                score_cutoff=_FUZZY_SCORE_CUTOFF,
                limit=limit,
            )
        duplicates = self._duplicates
        expanded = [
            (choice, score, row)
            for choice, score, at in hits
            for row in duplicates.get(choice, (rows[at],))
        ]
        expanded.sort(key=lambda hit: (-hit[1], hit[2]))
        return expanded[:limit]

    def _survivors(self, query: str) -> set[int]:
        """Return positions in ``_names`` that both filters let through."""
        total, length = len(self._names), len(query)
        shared = self._shared_counts(query)
        some = _flags(self._share_enough(shared, length), total)
        if length == 1:
            return set(compress(range(total), some))

        # partial_ratio slides the shorter string over the longer, and tries both
        # ways at equal lengths. The edit filter only slides the query.
        longer = bisect_right(self._lengths, length)
        found = set(compress(range(longer), some))
        if longer == total:
            return found

        if length >= 2 * _PIECE_LEN:
            # If the whole query is within the bound, some piece of it is within
            # its share of the bound.
            pieces = length // _PIECE_LEN
            edits = _max_edits(length) // pieces
            cuts = [length * i // pieces for i in range(pieces + 1)]
            ends = 0
            for begin, end in pairwise(cuts):
                ends |= self._near_ends(query[begin:end], edits, longer)[-1]
            near = self._names_at(ends)
            return found.union([name for name in near if some[name]])

        # Windows as long as the query can be anywhere in the name. They need more
        # shared characters, and have an extra one for each dropped one.
        dropped = 3 * length // 10
        if length <= _SPLIT_EDITS_MAX_LEN:
            rows = self._near_ends_split(query, longer)
            full = rows[dropped][dropped]
            short = 0
            for row in rows:
                short |= row[-1]
        else:
            row = self._near_ends(query, _max_edits(length), longer)
            full, short = row[2 * dropped], row[-1]
        most = _flags(shared[-1], total)
        found.update([name for name in self._names_at(full) if most[name]])
        if _min_common(length) < len(shared):
            # Shorter windows can do with fewer, but only at the ends of a name.
            short &= self._edge_mask(length)
            found.update([name for name in self._names_at(short) if some[name]])
        return found

    def _shared_counts(self, query: str) -> list[int]:
        """Return masks of the names sharing more than ``i`` characters, by ``i``."""
        shared = [0] * -(-7 * len(query) // 10)
        seen: Counter[str] = Counter()
        for char in query:
            seen[char] += 1
            mask = self._count_mask(char, seen[char])
            for i in range(len(shared) - 1, 0, -1):
                shared[i] |= shared[i - 1] & mask
            shared[0] |= mask
        return shared

    def _share_enough(self, shared: list[int], length: int) -> int:
        """Return the names sharing ``_min_common`` characters with the query.

        A name shorter than the query needs fewer. Names are sorted by length, so
        each requirement covers one run of them.
        """
        need = _min_common(length)
        total = len(self._names)
        result = 0
        begin = bisect_right(self._lengths, 0)
        for wanted in range(1, need):
            # The longest name for which _min_common is still ``wanted``.
            end = bisect_right(self._lengths, 13 * wanted // 7)
            run = (1 << (total - begin)) - (1 << (total - end))
            result |= shared[wanted - 1] & run
            begin = end
        return result | (shared[need - 1] & ((1 << (total - begin)) - 1))

    def _near_ends(self, piece: str, edits: int, longer: int) -> list[int]:
        """Return where matches of *piece* end in the names from *longer* on.

        Item ``k`` covers stretches of text at most ``k`` insertions and
        deletions away. This is the Wu-Manber recurrence run over the text
        instead of the pattern: each row holds the ends of matches of the
        characters read so far, one bit to the left of the next character.
        """
        everywhere = (1 << (len(self._text) - self._starts[longer] + 1)) - 1
        row = [everywhere] * (edits + 1)
        for read, char in enumerate(piece, 1):
            mask = (self._text_mask(char) << 1) & everywhere
            near = (row[0] & mask) >> 1
            following = [near]
            for k in range(1, edits + 1):
                if k >= read:
                    near = everywhere
                else:
                    # Matched or inserted a text character, or dropped a query one.
                    near = (((row[k] & mask) | near) >> 1) | row[k - 1]
                following.append(near)
            row = following
        return row

    def _near_ends_split(self, query: str, longer: int) -> list[list[int]]:
        """Return where matches of *query* end, by dropped and extra characters.

        The same recurrence as ``_near_ends``. Item ``[d][e]`` covers stretches
        of text that lack at most ``d`` query characters and hold at most ``e``
        others.
        """
        everywhere = (1 << (len(self._text) - self._starts[longer] + 1)) - 1
        extras = _max_extras(len(query))
        rows = [[everywhere] * (extra + 1) for extra in extras]
        for read, char in enumerate(query, 1):
            mask = (self._text_mask(char) << 1) & everywhere
            following: list[list[int]] = []
            for dropped, row in enumerate(rows):
                if dropped >= read:
                    following.append(row)
                    continue
                near = 0
                ends: list[int] = []
                for extra, before in enumerate(row):
                    near = ((before & mask) | near) >> 1
                    if dropped:
                        near |= rows[dropped - 1][extra]
                    ends.append(near)
                following.append(ends)
            rows = following
        return rows

    def _names_at(self, positions: int) -> set[int]:
        """Return the names at the bytes of *positions* that hold a set bit.

        A byte can span several names, so this may return their neighbours too.
        """
        size = len(self._text) // 8
        # The extra byte takes the bit to the left of the first character.
        data = positions.to_bytes(size + 1, "big")[1:]
        # Nearly all bytes are zero, so skip them eight at a time.
        used: list[int] = []
        for begin in compress(range(0, size, 8), memoryview(data).cast("Q")):
            used += compress(range(begin, begin + 8), data[begin : begin + 8])

        owners = self._byte_names
        spans = [(owners[byte], owners[byte + 1]) for byte in used]
        names = {first for first, _ in spans}
        for first, last in spans:
            if last > first:
                names.update(range(first + 1, last + 1))
        return names


class FuzzyMatch(NamedTuple):
    """A name row that ``fuzzy_matches`` found close to the query."""

    row: NameRow
    score: float
    typo_count: int

    def rank(self) -> tuple[int, int, int]:
        """Order the matches of one entity as ``sort_key`` orders candidates.

        An exact match needs no field of its own, because it is the one without typos.
        """
        value_norm, _, kind, is_preferred, _ = self.row
        return (
            self.typo_count,
            name_kind_rank(kind, is_preferred=is_preferred),
            len(value_norm),
        )

    def candidate(
        self,
        *,
        prominence: float = 0.0,
        pack_id: str | None = None,
        entity_type: str | None = None,
        canonical_name: str | None = None,
        store: EntityStore | None = None,
    ) -> SuggestCandidate:
        """Return the match as a candidate with the given entity fields."""
        value_norm, entity_id, kind, is_preferred, value = self.row
        return SuggestCandidate(
            entity_id=entity_id,
            match_class=MatchClass.FUZZY,
            exact_match=self.typo_count == 0,
            typo_count=self.typo_count,
            prominence=prominence,
            name_kind_rank=name_kind_rank(kind, is_preferred=is_preferred),
            matched_value_norm=value_norm,
            match_score=self.score,
            pack_id=pack_id,
            entity_type=entity_type,
            canonical_name=canonical_name,
            matched_value=value,
            _store=store,
        )


def fuzzy_candidates(
    query_norm: str,
    names: list[NameRow],
    *,
    top_k: int,
    choices: list[str] | None = None,
    scope: GenerationContext | None = None,
) -> list[SuggestCandidate]:
    """Return ``fuzzy_matches`` as candidates, one for each matched name row.

    They are not deduped by entity_id; the caller handles that. ``pack_id``,
    ``entity_type``, ``canonical_name``, and ``prominence`` are left at sentinel
    values (``None`` / 0.0).
    """
    matches = fuzzy_matches(
        query_norm, names, top_k=top_k, choices=choices, scope=scope
    )
    return [match.candidate() for match in matches]


def fuzzy_matches(
    query_norm: str,
    names: list[NameRow],
    *,
    top_k: int,
    choices: list[str] | None = None,
    scope: GenerationContext | None = None,
    index: FuzzyNameIndex | None = None,
) -> list[FuzzyMatch]:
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
        index: Optional index built from the same ``choices``. It returns the
            same hits without scoring every name.

    Returns:
        One ``FuzzyMatch`` for each matched name row, best score first.
    """
    if not query_norm or not names:
        return []

    from rapidfuzz.distance import DamerauLevenshtein

    max_pool = 500
    fuzzy_pool = min(max(top_k * 5, 50), max_pool)

    limit = fuzzy_pool if scope is None else max_pool + 1
    if index is not None:
        raw_hits = index.extract(query_norm, limit)
    else:
        from rapidfuzz import fuzz, process

        # Use caller-supplied choices when available to avoid a per-call rebuild.
        if choices is None:
            choices = [row[0] for row in names]
        raw_hits = process.extract(
            query_norm,
            choices,
            scorer=fuzz.partial_ratio,
            score_cutoff=_FUZZY_SCORE_CUTOFF,
            limit=limit,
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

    return [
        FuzzyMatch(
            row=names[idx],
            score=float(score),
            typo_count=DamerauLevenshtein.distance(query_norm, matched_norm),
        )
        for matched_norm, score, idx in raw_hits
        if len(matched_norm) >= min_candidate_len
    ]
