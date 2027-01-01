"""Misspelt-name detection behind ``parse(correct_spelling=True)``.

``SpellingIndex`` finds words and phrases one or two edits away from a stored
name. A pack opts in through ``ParsePolicy.spelling_types``. Only geo does, and
only for countries: in the city and admin tiers most words are close to some
name.

A correction needs all of the following:

- one edit when both texts have at least ``_ONE_EDIT_LETTERS`` letters, two when
  both have at least ``_TWO_EDIT_LETTERS``. Swapping two neighbours is one edit.
- a single entity owning every name at the smallest distance.
- no closer name of a type in ``ParsePolicy.spelling_rivals``. The whole phrase
  is then left alone: "Northern Irelnd" is not Ireland. The phrases of
  ``deny_list.json`` count too: "New Mexcio" is not Mexico.
- words of one phrase, so a semicolon, comma or full stop ends the search.
- a name in Latin, Greek or Cyrillic letters.
- the changed words match the name's words one by one, first letter included.
- no overlap with an exact mention, which always wins.
- a text that is not in the reviewed ``spelling_exclusions.json``, the ordinary
  words that happen to be close to a country name ("malaria", "nigerian").

The index is built on first use, so a caller that never sets the option does not
pay for it. The word file also holds two lists that ``PackAutomaton`` reads: the
ordinary words that equal a name without its accents, and the organization names
that are ordinary words.
"""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import re
import unicodedata
from array import array
from collections.abc import Collection, Iterator
from functools import cache, lru_cache
from itertools import combinations
from typing import TYPE_CHECKING, NamedTuple, cast

from rapidfuzz.distance import OSA

from resolvekit._core.parse._store_cache import StoreCache, drop_entries, entries_for
from resolvekit._core.parse.denylist import PHRASES, reads_as_phrase
from resolvekit._core.parse.offsets import normalize_aligned
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit._core.util.string_table import StringTable

if TYPE_CHECKING:
    from resolvekit._core.store.interface import EntityStore

_ONE_EDIT_LETTERS = 6
_TWO_EDIT_LETTERS = 9
_MAX_EDITS = 2

# Shorter names are never the correction, but they still count as rivals:
# "nigeri" is one edit from both Nigeria and Niger.
_RIVAL_LETTERS = _ONE_EDIT_LETTERS - 1

# Two texts within _MAX_EDITS of each other have prefixes of this length that
# agree after at most that many deletions from each. This is the SymSpell
# lookup. Hashing prefixes instead of whole names keeps the index small.
_PREFIX_LENGTH = 7
_NEAR_CACHE_SIZE = 8192

_WORD_BREAK = re.compile(r"[\s\-]+")

# What may stand between two words of one name: spaces, hyphens, apostrophes,
# "&", Markdown emphasis and the line break of wrapped text, but no blank line.
# A full stop may follow a short word, as in "St.".
_NAME_GAP = re.compile(r"[\s\-\u2010-\u2015'\u2019\u2018`\u00b4&*_]*")
_BLANK_LINE = re.compile(r"\n\s*\n")
_ABBREVIATION_LETTERS = 4

# The letter limits suit scripts that write their vowels. In Arabic and Hebrew a
# six-letter word is often a whole phrase, and one letter turns "Suez" into
# "Sweden". Greek, Cyrillic and Latin are the scripts measured so far.
_SCRIPTS = ("LATIN", "CYRILLIC", "GREEK")


def _read_exclusions() -> bytes:
    return (
        importlib.resources.files("resolvekit")
        .joinpath("_data/parse/spelling_exclusions.json")
        .read_bytes()
    )


class WordLists(NamedTuple):
    """Reviewed ordinary words, normalized, that parse() must not link.

    ``terms`` are close to a country name. ``unaccented`` equal a stored name
    without its accents. ``name_words`` are names of bundled organizations and
    groups of countries, each with the entities holding it, that link only in
    their stored capitals. ``other_uses`` are names of bundled organizations that mostly
    mean something else in a sentence, such as "3M", with the same, and never link.
    ``place_words`` are names of bundled places, each with the
    entities holding it, that are ordinary words unless their last word has a capital.
    """

    terms: frozenset[str]
    unaccented: frozenset[str]
    name_words: dict[str, frozenset[str]]
    other_uses: dict[str, frozenset[str]]
    place_words: dict[str, frozenset[str]]
    digest: str


@cache
def load_word_lists() -> WordLists:
    """Read the shipped word lists once."""
    payload = _read_exclusions()
    lists = json.loads(payload)

    def owners(words: dict[str, list[str]]) -> dict[str, frozenset[str]]:
        return {word: frozenset(entity_ids) for word, entity_ids in words.items()}

    return WordLists(
        terms=frozenset(lists["terms"]),
        unaccented=frozenset(lists["unaccented"]),
        name_words=owners(lists["name_words"]["words"]),
        other_uses=owners(lists["other_uses"]),
        place_words=owners(lists["place_words"]),
        digest=hashlib.sha256(payload).hexdigest(),
    )


def spelling_exclusions_identity() -> str:
    """Verify the shipped exclusions against the bytes in use."""
    digest = load_word_lists().digest
    if hashlib.sha256(_read_exclusions()).hexdigest() != digest:
        raise ValueError("Parse spelling exclusions changed since loading")
    return digest


class Correction(NamedTuple):
    """One misspelt name, with offsets into the raw text.

    ``entity_id`` is empty for the name of a rival, which is never linked.
    """

    start: int
    end: int
    surface: str
    entity_id: str
    text_norm: str
    name_norm: str
    distance: int


class _Token(NamedTuple):
    start: int
    end: int
    has_digit: bool


class SpellingIndex:
    """Edit-distance lookup over the names of a few entity types.

    Args:
        store: Entity data store to read names from.
        profile: Normalization profile of the pack.
        entity_types: Exact entity types whose names can be corrections.
        rival_types: Exact entity types whose misspelt names block a correction.
        exclusions: Normalized texts that are never corrected.
    """

    def __init__(
        self,
        *,
        store: EntityStore,
        profile: NormalizationProfile,
        entity_types: frozenset[str],
        exclusions: Collection[str],
        rival_types: frozenset[str] = frozenset(),
    ) -> None:
        self._profile = profile
        self._exclusions = exclusions

        owners: dict[str, set[str]] = {}
        for name, entity_id in cast(
            Iterator[tuple[str, str]],
            store.iter_names(entity_type_prefixes=entity_types | rival_types),
        ):
            if _letters(name) >= _RIVAL_LETTERS and _writes_vowels(name):
                owners.setdefault(name, set()).add(entity_id)
        # The store filters by type prefix. Keep the listed types only.
        types = store.entity_types_by_id(
            {eid for ids in owners.values() for eid in ids}
        )
        # Normalized name -> entities that carry it.
        self.names: dict[str, frozenset[str]] = {}
        # An empty set marks a rival's name.
        for name, ids in owners.items():
            kept = frozenset(eid for eid in ids if types.get(eid) in entity_types)
            if kept or any(types.get(eid) in rival_types for eid in ids):
                self.names[name] = kept
        phrases = {normalize_aligned(phrase, profile)[0] for phrase in PHRASES}
        # The phrases that are not a stored name.
        self._phrases = frozenset(
            name
            for name in phrases - self.names.keys()
            if _letters(name) >= _RIVAL_LETTERS and _writes_vowels(name)
        )
        self.names |= dict.fromkeys(self._phrases, frozenset())

        self._max_length = max(map(len, self.names), default=0) + _MAX_EDITS
        # Many names share a prefix. Each keeps its own list of names.
        by_prefix: dict[str, list[str]] = {}
        for name in self.names:
            by_prefix.setdefault(name[:_PREFIX_LENGTH], []).append(name)
        self._by_prefix = list(by_prefix.values())
        # Row in _variants -> the number of the prefix that it comes from.
        self._variant_prefixes = array("I")

        def variants() -> Iterator[str]:
            for number, prefix in enumerate(by_prefix):
                found = _deletions(prefix)
                self._variant_prefixes.extend([number] * len(found))
                yield from found

        self._variants = StringTable(variants())
        # Text repeats its words, so most prefixes come up again.
        self._near = lru_cache(maxsize=_NEAR_CACHE_SIZE)(self._names_near)

    def find(
        self, raw: str, *, taken: Collection[tuple[int, int]] = ()
    ) -> list[Correction]:
        """Return non-overlapping corrections in *raw*, in text order.

        The longest correction wins an overlap, as with exact mentions. A
        misspelt rival competes too and leaves its words uncorrected.

        Args:
            raw: Original text.
            taken: Raw ``(start, end)`` spans of exact mentions, left alone.
        """
        found = sorted(
            self.candidates(raw, taken),
            key=lambda c: (c.start - c.end, c.distance, c.start),
        )
        selected: list[Correction] = []
        for item in found:
            if all(item.end <= s.start or item.start >= s.end for s in selected):
                selected.append(item)
        return sorted((c for c in selected if c.entity_id), key=lambda c: c.start)

    def candidates(
        self, raw: str, taken: Collection[tuple[int, int]] = ()
    ) -> Iterator[Correction]:
        """Yield every correctable window of whole words, rivals included."""
        text, starts, ends = normalize_aligned(raw, self._profile)
        for run in _runs(_tokens(text, raw, starts, ends), starts, ends, taken, raw):
            for i, first in enumerate(run):
                for last in run[i:]:
                    length = last.end - first.start
                    if length > self._max_length:
                        break
                    if length < _ONE_EDIT_LETTERS:
                        continue
                    prefix = text[
                        first.start : min(last.end, first.start + _PREFIX_LENGTH)
                    ]
                    names, longest = self._near(prefix)
                    if length > longest + _MAX_EDITS:
                        # From here on, longer windows share this prefix.
                        if length >= _PREFIX_LENGTH:
                            break
                        continue
                    window = text[first.start : last.end]
                    start = starts[first.start]
                    end = _absorb_marks(raw, ends[last.end - 1])
                    surface = raw[start:end]
                    if not reads_as_phrase(surface):
                        names -= self._phrases
                    match = self._closest(window, names)
                    if match is None:
                        continue
                    name, entity_id, distance = match
                    yield Correction(
                        start, end, surface, entity_id, window, name, distance
                    )

    def _names_near(self, prefix: str) -> tuple[frozenset[str], int]:
        """Return the names a text with this prefix can reach, and the longest."""
        names = frozenset(
            name
            for variant in _deletions(prefix)
            for row in self._variants.find(variant)
            for name in self._by_prefix[self._variant_prefixes[row]]
        )
        return names, max(map(len, names), default=-_MAX_EDITS)

    def _closest(
        self, window: str, names: frozenset[str]
    ) -> tuple[str, str, int] | None:
        """Return ``(name, entity_id, distance)`` for the one entity *window* means.

        The ID is empty when a rival's name is among the closest.
        """
        letters = _letters(window)
        if letters < _ONE_EDIT_LETTERS or window in self._exclusions:
            return None
        allowed = _MAX_EDITS if letters >= _TWO_EDIT_LETTERS else 1
        best = allowed + 1
        closest: list[str] = []
        for name in names:
            if abs(len(name) - len(window)) > allowed:
                continue
            distance = OSA.distance(window, name, score_cutoff=allowed)
            if distance > 1 and _letters(name) < _TWO_EDIT_LETTERS:
                continue
            if distance < best:
                best, closest = distance, [name]
            elif distance == best and distance <= allowed:
                closest.append(name)
        # Zero edits is a stored name, which exact detection has already judged.
        if not closest or best == 0:
            return None
        owners = frozenset().union(*(self.names[name] for name in closest))
        rivals = [name for name in closest if not self.names[name]]
        if rivals:
            closest = rivals
        elif len(owners) != 1:
            return None
        usable = [
            name
            for name in sorted(closest)
            if _letters(name) >= _ONE_EDIT_LETTERS and self._word_by_word(window, name)
        ]
        if not usable:
            return None
        return usable[0], "" if rivals else next(iter(owners)), best

    def _word_by_word(self, window: str, name: str) -> bool:
        """Whether every changed word of *window* reads as a misspelling.

        The edits allowed for a phrase could otherwise all fall on one short
        word: "new car" is not New Cal, nor "north africa" South Africa. The
        first letter has to match too, since typing errors rarely touch it and
        ordinary words often differ there ("felice", "Belice").
        """
        ours, theirs = _WORD_BREAK.split(window), _WORD_BREAK.split(name)
        if len(ours) != len(theirs):
            return False
        changed = [(a, b) for a, b in zip(ours, theirs, strict=True) if a != b]
        # A single changed word may be short in a long phrase: "saudi arbia".
        short_words_pass = len(changed) == 1 and _letters(window) >= _TWO_EDIT_LETTERS
        for word, target in changed:
            if word[:1] != target[:1] or word in self._exclusions:
                return False
            edits = OSA.distance(word, target)
            letters = min(_letters(word), _letters(target))
            if edits > 1 and letters < _TWO_EDIT_LETTERS:
                return False
            if letters < _ONE_EDIT_LETTERS and not short_words_pass:
                return False
        return True


# Per store: (data version, pack, types, rival types, profile flags) -> index
_INDEX_CACHE: StoreCache[SpellingIndex] = {}


def build_or_get_index(
    *,
    store: EntityStore,
    profile: NormalizationProfile,
    pack_id: str,
    entity_types: frozenset[str],
    data_version_summary: str,
    rival_types: frozenset[str] = frozenset(),
) -> SpellingIndex:
    """Return the cached index of this store and pack, building it if needed."""
    # A pack may subclass the profile with unhashable fields, as for the automaton.
    flags = tuple(getattr(profile, name) for name in NormalizationProfile.model_fields)
    key = (data_version_summary, pack_id, entity_types, rival_types, flags)
    cache = entries_for(_INDEX_CACHE, store)
    index = cache.get(key)
    if index is None:
        index = cache.setdefault(
            key,
            SpellingIndex(
                store=store,
                profile=profile,
                entity_types=entity_types,
                exclusions=load_word_lists().terms,
                rival_types=rival_types,
            ),
        )
    return index


def invalidate(store: EntityStore) -> None:
    """Evict the indexes built from *store*."""
    drop_entries(_INDEX_CACHE, store)


def _letters(text: str) -> int:
    return sum(map(str.isalpha, text))


def _writes_vowels(text: str) -> bool:
    return all(
        unicodedata.name(char, "").startswith(_SCRIPTS)
        for char in text
        if char.isalpha()
    )


def _deletions(text: str) -> set[str]:
    """Return *text* with up to ``_MAX_EDITS`` characters removed."""
    return {
        "".join(kept)
        for size in range(max(0, len(text) - _MAX_EDITS), len(text) + 1)
        for kept in combinations(text, size)
    }


def _is_mark(char: str) -> bool:
    return unicodedata.category(char)[0] == "M"


def _absorb_marks(raw: str, end: int) -> int:
    """Move *end* past combining marks, which belong to the letter before them."""
    while end < len(raw) and _is_mark(raw[end]):
        end += 1
    return end


def _tokens(
    text: str, raw: str, starts: list[int], ends: list[int]
) -> Iterator[_Token]:
    """Yield the words of the normalized text.

    Normalization can drop raw characters between two letters. Dropped
    punctuation ends a word ("Kenya/Uganda"); a dropped combining mark does not.
    """
    begin: int | None = None
    has_digit = False
    for i, char in enumerate(text):
        in_word = char.isalnum() or char == "_" or _is_mark(char)
        glued = i == 0 or all(map(_is_mark, raw[ends[i - 1] : starts[i]]))
        if begin is not None and not (in_word and glued):
            yield _Token(begin, i, has_digit)
            begin = None
        if in_word:
            if begin is None:
                begin, has_digit = i, False
            has_digit = has_digit or not (char.isalpha() or _is_mark(char))
    if begin is not None:
        yield _Token(begin, len(text), has_digit)


def _same_phrase(previous: _Token, gap: str) -> bool:
    """Whether the raw text after *previous* can stand inside one name."""
    gap = "".join(char for char in gap if not _is_mark(char))
    if previous.end - previous.start <= _ABBREVIATION_LETTERS:
        gap = gap.removeprefix(".")
    return _NAME_GAP.fullmatch(gap) is not None and not _BLANK_LINE.search(gap)


def _runs(
    tokens: Iterator[_Token],
    starts: list[int],
    ends: list[int],
    taken: Collection[tuple[int, int]],
    raw: str,
) -> Iterator[list[_Token]]:
    """Split the words into runs that no correction can cross.

    A run ends at an exact mention, at a word holding a digit and at punctuation
    that ends a phrase or a list item.
    """
    spans = sorted(taken)
    cursor = 0
    run: list[_Token] = []
    for token in tokens:
        start, end = starts[token.start], ends[token.end - 1]
        if run and not _same_phrase(run[-1], raw[ends[run[-1].end - 1] : start]):
            yield run
            run = []
        while cursor < len(spans) and spans[cursor][1] <= start:
            cursor += 1
        if token.has_digit or (cursor < len(spans) and spans[cursor][0] < end):
            if run:
                yield run
            run = []
        else:
            run.append(token)
    if run:
        yield run


__all__ = [
    "Correction",
    "SpellingIndex",
    "build_or_get_index",
    "invalidate",
    "load_word_lists",
    "spelling_exclusions_identity",
]
