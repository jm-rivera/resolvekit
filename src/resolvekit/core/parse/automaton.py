"""Per-pack matcher for entity surface-form detection.

``PackAutomaton`` builds lazily from ``EntityStore.iter_names()``, matches
against the normalized form of free text, and maps normalized-string spans
back to raw-string offsets via ``normalize_aligned``.  SMALL/LARGE tier gating
ensures a country-only request never forces the city (LARGE) names resident.

A match starts and ends at word boundaries of the raw text, so ``find`` looks up
the text between each pair of boundaries in a dictionary of names. It tries only
the lengths that names with the same first characters have.
"""

from __future__ import annotations

import unicodedata
from array import array
from bisect import bisect_left
from collections.abc import Iterator
from contextlib import suppress
from itertools import accumulate, filterfalse
from typing import NamedTuple, cast

from resolvekit.core.parse._store_cache import StoreCache, drop_entries, entries_for
from resolvekit.core.parse.offsets import normalize_aligned
from resolvekit.core.parse.spelling import load_word_lists
from resolvekit.core.store.interface import EntityStore
from resolvekit.core.util.normalization import NormalizationProfile, fold_to_ascii

# The shared case-sensitive alias channel applies to short codes and acronyms.
_SHORT_ALPHA_MAX_LEN = 3

# How many first characters of a name select the lengths to try at an offset. A
# name uses the longest of these that it has, or its first character alone.
_LONG_HEAD = 5
_SHORT_HEAD = 2


def _load_ac():  # type: ignore[return]
    """Lazy loader for ahocorasick_rs — raises with install hint if absent."""
    try:
        import ahocorasick_rs
    except ImportError as exc:
        raise ImportError(
            "parse()/parse_bulk() require the 'ahocorasick_rs' package. "
            "Install with: pip install 'resolvekit[parsing]'"
        ) from exc
    return ahocorasick_rs


# Unicode categories whose presence at a span boundary indicates the span
# is glued to a word.  L* = letters, N* = numbers, Pc = connector punct.
def _is_word_char(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return cat[0] in {"L", "N"} or cat == "Pc"


class _WordChars(dict[str, bool]):
    """Whether each character seen so far is a word character.

    Reading a dictionary costs less than a call, and text has few distinct
    characters. The size limit bounds the memory that unusual text can take.
    """

    _MAX_SIZE = 4096

    def __missing__(self, ch: str) -> bool:
        is_word = _is_word_char(ch)
        if len(self) < self._MAX_SIZE:
            self[ch] = is_word
        return is_word


_WORD_CHARS = _WordChars()


class _RawHit(NamedTuple):
    """One surface-form detection in the raw input.

    Attributes:
        start: Start offset into the raw input string.
        end: End offset (exclusive) into the raw input string.
        surface: ``raw[start:end]`` — the raw text at this span.
        entity_ids: Entity IDs that share this normalized surface form.
        pack_id: The pack this automaton was built from.
        code_shaped: True when every name row contributing to this pattern
            is a code-shaped alias — a single-case ASCII ``alias`` ("AND",
            "per") whose length is ≤ ``_SHORT_ALPHA_MAX_LEN``.  Used by
            ``gate_span`` to gate the case-sensitive code channel.
        ordinary_word: True when the pattern is also an ordinary word and the
            surface has other capitals than every stored spelling of the name:
            "found" where "Found" is stored.
        stored_names: The normalized names that the surface spells without
            their accents. Empty when the surface is a stored name itself.
    """

    start: int
    end: int
    surface: str
    entity_ids: list[str]
    pack_id: str
    code_shaped: bool = False
    # Only mixed-case patterns need extra ownership information when scoped.
    noncode_owners: frozenset[str] | None = None
    ordinary_word: bool = False
    stored_names: tuple[str, ...] = ()

    @property
    def folded(self) -> bool:
        """Whether the surface is a stored name typed without its accents."""
        return bool(self.stored_names)


# ---------------------------------------------------------------------------
# Module-level automaton cache
# ---------------------------------------------------------------------------

# Scoped automata kept per store, data version, pack and profile. A pack's
# index_prefixes callback picks the scopes, so the data does not bound them.
_MAX_SCOPED_AUTOMATA = 4
_AUTOMATON_CACHE: StoreCache[PackAutomaton] = {}


def build_or_get_automaton(
    *,
    store: EntityStore,
    profile: NormalizationProfile,
    pack_id: str,
    small_or_full: str,
    small_prefixes: frozenset[str] | None,
    data_version_summary: str,
) -> PackAutomaton:
    """Return a cached ``PackAutomaton`` or build and cache a new one.

    Each store has its own entries, keyed by data version, pack and index
    settings, so equivalent policies reuse the automaton across ``parse()``
    calls. The entries go when the store is garbage collected. Call
    ``invalidate(store)`` to force eviction when the store object is reused
    after a data change.
    Each store, pack and profile keeps its full automaton and up to
    ``_MAX_SCOPED_AUTOMATA`` scoped ones, dropping the least recently used.

    Args:
        store: EntityStore to enumerate names from.
        profile: Normalization profile for the pack.
        pack_id: Pack identifier (e.g. ``"geo"``).
        small_or_full: ``"small"`` or ``"full"`` — included in the key.
        small_prefixes: Entity-type prefixes for the SMALL tier, or
            ``None`` for the full build.
        data_version_summary: Opaque version string from the caller (e.g.
            ``Resolver._summary_data_version()``); keyed as-is.

    Returns:
        A built (and cached) :class:`PackAutomaton`.
    """
    # Only the base profile flags affect aligned normalization. A pack may
    # subclass the profile with unhashable fields for its own use.
    profile_flags = tuple(
        getattr(profile, name) for name in NormalizationProfile.model_fields
    )
    key = (
        data_version_summary,
        pack_id,
        small_or_full,
        small_prefixes,
        profile_flags,
    )
    cache = entries_for(_AUTOMATON_CACHE, store)
    cached = cache.get(key)
    if cached is not None:
        # Another thread may have evicted the key since the lookup.
        with suppress(KeyError):
            cache.move_to_end(key)
        return cached
    automaton = cache.setdefault(
        key,
        PackAutomaton(
            store=store,
            profile=profile,
            pack_id=pack_id,
            small_prefixes=small_prefixes,
        ),
    )
    if small_prefixes is not None:
        group = (key[0], key[1], key[4])
        scoped = [
            k for k in list(cache) if k[3] is not None and (k[0], k[1], k[4]) == group
        ]
        for k in scoped[:-_MAX_SCOPED_AUTOMATA]:
            cache.pop(k, None)
    return automaton


def invalidate(store: EntityStore) -> None:
    """Evict all cached automata keyed on *store*.

    Useful when a remote-tier fetch replaces data within the same store
    object without creating a new one.
    """
    drop_entries(_AUTOMATON_CACHE, store)


# ---------------------------------------------------------------------------
# PackAutomaton
# ---------------------------------------------------------------------------


class _OwnerTable:
    """The entity IDs of each pattern, in the order they were added.

    Flat arrays take about a fifth of the memory of one list of strings per
    pattern. Call ``group`` after the last ``add`` and before the first read.
    """

    def __init__(self) -> None:
        # The IDs in UTF-8, one after another, and where each one starts.
        self._ids = bytearray()
        self._id_starts = array("I", [0])
        self._last_id: str | None = None
        # One item per row. Once grouped, the rows of pattern i start at
        # _pattern_starts[i] in _row_ids, and _row_patterns is empty.
        self._row_patterns = array("I")
        self._row_ids = array("I")
        self._pattern_starts = array("I", [0])

    def add(self, pattern: int, entity_id: str) -> None:
        # Stores list the names of an entity together, so this drops most repeats.
        if entity_id != self._last_id:
            self._last_id = entity_id
            self._ids += entity_id.encode()
            self._id_starts.append(len(self._ids))
        self._row_patterns.append(pattern)
        self._row_ids.append(len(self._id_starts) - 2)

    def group(self, pattern_count: int) -> None:
        """Sort the rows by pattern. The rows of one pattern keep their order."""
        counts = array("I", [0]) * pattern_count
        for pattern in self._row_patterns:
            counts[pattern] += 1
        self._pattern_starts = array("I", accumulate(counts, initial=0))
        free = self._pattern_starts[:]
        grouped = array("I", [0]) * len(self._row_ids)
        for pattern, row_id in zip(self._row_patterns, self._row_ids, strict=True):
            grouped[free[pattern]] = row_id
            free[pattern] += 1
        self._row_ids = grouped
        self._row_patterns = array("I")

    def append_union(self, patterns: list[int]) -> None:
        """Add a pattern that has all the rows of *patterns*. Call after ``group``."""
        for pattern in patterns:
            first, last = self._pattern_starts[pattern : pattern + 2]
            self._row_ids += self._row_ids[first:last]
        self._pattern_starts.append(len(self._row_ids))

    def __len__(self) -> int:
        return len(self._pattern_starts) - 1

    def __getitem__(self, pattern: int) -> list[str]:
        first, last = self._pattern_starts[pattern : pattern + 2]
        starts = self._id_starts
        return [
            self._ids[starts[i] : starts[i + 1]].decode()
            for i in self._row_ids[first:last]
        ]


def unaccented_spelling(name: str) -> str | None:
    """Return the normalized *name* as typed without its accents.

    None when the name has no accents, cannot be written in ASCII, or is so short
    that its unaccented form would read as a code.
    """
    if len(name) <= _SHORT_ALPHA_MAX_LEN or name.isascii():
        return None
    return fold_to_ascii(name)


class PackAutomaton:
    """Dictionary of surface forms + side-table for one pack (per tier group).

    The dictionary maps each normalized name to a pattern index, and a parallel
    side-table maps that index to entity IDs. Built from store.iter_names(); the
    build is cached and reused across parse() calls. SMALL/LARGE gating mirrors
    SymSpell: a country-only request never forces the city (LARGE) names resident.

    Args:
        store: Entity data store to enumerate surface forms from.
        profile: Normalization profile for this pack; used both to build
            the pattern set and to normalize query text at match time.
        pack_id: Pack identifier carried through to ``_RawHit.pack_id``.
        small_prefixes: When provided, only entity types starting with one
            of these prefixes are enumerated (SMALL tier).  ``None``
            enumerates all (full build).
    """

    def __init__(
        self,
        *,
        store: EntityStore,
        profile: NormalizationProfile,
        pack_id: str,
        small_prefixes: frozenset[str] | None,
    ) -> None:
        self._profile = profile
        self._pack_id = pack_id
        # Normalized name → pattern index. Unaccented spellings come last.
        self._patterns: dict[str, int] = {}
        # Head of the names → their lengths, as a bit set.
        self._lengths: dict[str, int] = {}
        # First character of the names → 2 if it is a name itself, otherwise 0.
        self._first_chars: dict[str, int] = {}
        self._owners = _OwnerTable()
        # Indexes of the code-shaped patterns.
        self._code_shaped: set[int] = set()
        self._mixed: dict[int, frozenset[str]] = {}
        # Same normalization, but capitals still differ.
        self._cased_profile = profile.model_copy(update={"casefold": False})
        # pattern_index → stored spellings of a name that is an ordinary word
        self._spellings: dict[int, set[str]] = {}
        self._build(store, small_prefixes)

    def _build(self, store: EntityStore, small_prefixes: frozenset[str] | None) -> None:
        """Enumerate names and build the dictionary and side-tables."""
        _load_ac()
        words = load_word_lists()
        spellings: dict[str, set[str]] = {}

        # Track alias casing only for the short keys on which a code and a name
        # could collide.
        # Bundled data stores some ISO codes in lower case ("per" for Peru), so
        # either single case marks a code; mixed case ("KfW") is a name.
        pattern_index = self._patterns
        code_keys: set[str] = set()
        noncode: dict[str, set[str]] = {}

        for value_norm, entity_id, name_kind, value in cast(
            Iterator[tuple[str, str, str, str]],
            store.iter_names(
                entity_type_prefixes=small_prefixes,
                with_name_meta=True,
            ),
        ):
            if not value_norm:
                continue
            index = pattern_index.setdefault(value_norm, len(pattern_index))
            self._owners.add(index, entity_id)
            if value_norm in words.name_words:
                spellings.setdefault(value_norm, set()).add(self._cased(value))
            # Most names are longer, so test the length first.
            row_is_code_shaped = (
                len(value) <= _SHORT_ALPHA_MAX_LEN
                and name_kind == "alias"
                and value.isascii()
                and value.isalpha()
                and value in (value.upper(), value.lower())
            )
            if row_is_code_shaped:
                code_keys.add(value_norm)
            elif len(value_norm) <= _SHORT_ALPHA_MAX_LEN:
                noncode.setdefault(value_norm, set()).add(entity_id)

        self._owners.group(len(pattern_index))
        for pattern in code_keys:
            index = pattern_index[pattern]
            if pattern in noncode:
                self._mixed[index] = frozenset(noncode[pattern])
            else:
                self._code_shaped.add(index)
        for pattern, stored in spellings.items():
            index = pattern_index[pattern]
            # An owner outside the list brought the name from other data, where
            # any capitals link.
            if words.name_words[pattern].issuperset(self._owners[index]):
                self._spellings[index] = stored

        # Text often drops the accents of a name. A spelling that is itself a
        # stored name keeps its own owners, and an ordinary word is left alone.
        accented: dict[str, list[str]] = {}
        for name in filterfalse(str.isascii, pattern_index):
            spelling = unaccented_spelling(name)
            if (
                spelling is not None
                and spelling not in pattern_index
                and spelling not in words.unaccented
            ):
                accented.setdefault(spelling, []).append(name)
        self._first_folded = len(pattern_index)
        self._accented = [tuple(names) for names in accented.values()]
        for names in self._accented:
            self._owners.append_union([pattern_index[name] for name in names])

        for spelling in accented:
            pattern_index[spelling] = len(pattern_index)

        lengths = self._lengths
        for name in pattern_index:
            length = len(name)
            if length >= _SHORT_HEAD:
                head = name[: _LONG_HEAD if length >= _LONG_HEAD else _SHORT_HEAD]
                lengths[head] = lengths.get(head, 0) | 1 << length
        self._first_chars = {
            ch: 2 if ch in pattern_index else 0
            for ch in {name[0] for name in pattern_index}
        }

    def _cased(self, text: str) -> str:
        return normalize_aligned(text, self._cased_profile)[0]

    @property
    def pattern_count(self) -> int:
        """Number of unique surface patterns, unaccented spellings included."""
        return len(self._owners)

    def find(self, raw: str, *, overlapping: bool = False) -> list[_RawHit]:
        """Detect surface forms in raw text, returning raw-offset hits.

        Normalizes raw with this pack's profile (offset-aligned), looks up the
        normalized spans whose RAW text starts and ends at a word boundary, and
        maps each match back to raw offsets. Each hit carries
        (start, end, surface=raw[start:end], entity_ids).

        Args:
            raw: Free-text input string in its original (un-normalized) form.

        Returns:
            List of :class:`_RawHit` instances ordered by match position.
            Set overlapping=True to defer leftmost-longest selection until
            after caller type filtering.
        """
        if not raw or not self._patterns:
            return []

        normalized, raw_starts, raw_ends = normalize_aligned(raw, self._profile)
        if not normalized:
            return []

        hits: list[_RawHit] = []
        for start, neg_end, _, _, pat_idx in sorted(
            self._matches(raw, normalized, raw_starts, raw_ends)
        ):
            end = -neg_end
            entity_ids = self._owners[pat_idx]
            surface = raw[start:end]
            spellings = self._spellings.get(pat_idx)
            hits.append(
                _RawHit(
                    start=start,
                    end=end,
                    surface=surface,
                    entity_ids=entity_ids,
                    pack_id=self._pack_id,
                    code_shaped=pat_idx in self._code_shaped,
                    noncode_owners=self._mixed.get(pat_idx),
                    ordinary_word=spellings is not None
                    and self._cased(surface) not in spellings,
                    stored_names=(
                        self._accented[pat_idx - self._first_folded]
                        if pat_idx >= self._first_folded
                        else ()
                    ),
                )
            )

        return hits if overlapping else leftmost_longest(hits)

    def _matches(
        self, raw: str, normalized: str, raw_starts: list[int], raw_ends: list[int]
    ) -> list[tuple[int, int, int, int, int]]:
        """Return the names between word boundaries of *raw*, in no set order.

        Each is ``(raw start, -raw end, normalized end, normalized start, pattern
        index)``, so sorting puts the longest name at each raw offset first.
        A span is dropped when the raw character before or after it is a letter,
        digit or connector punctuation, because it is glued to a larger word.
        """
        glued = [*map(_WORD_CHARS.__getitem__, raw)]
        # The end of the text is a boundary. So is its start, read as glued[-1].
        glued.append(False)

        # Normalized characters can share a raw one ("ß" gives "ss"), so test
        # every normalized offset, for starts and for ends.
        lengths_of = self._lengths.get
        first_chars = self._first_chars
        starts = [
            (ns, wanted)
            for ns, ch in enumerate(normalized)
            if ch in first_chars
            and not glued[raw_starts[ns] - 1]
            and (
                wanted := first_chars[ch]
                | lengths_of(normalized[ns : ns + _SHORT_HEAD], 0)
                | lengths_of(normalized[ns : ns + _LONG_HEAD], 0)
            )
        ]
        if not starts:
            return []
        is_end = [False]
        is_end += [not glued[end] for end in raw_ends]
        size = len(normalized)

        pattern_of = self._patterns.get
        matches: list[tuple[int, int, int, int, int]] = []
        for ns, wanted in starts:
            # Step through the lengths, shortest first, by their set bits. Walking
            # the word ends up to the longest name is slow when a name is very long.
            lengths = wanted
            while lengths:
                lowest = lengths & -lengths
                lengths ^= lowest
                ne = ns + lowest.bit_length() - 1
                if ne > size:
                    break
                if is_end[ne]:
                    pattern = pattern_of(normalized[ns:ne])
                    if pattern is not None:
                        matches.append(
                            (raw_starts[ns], -raw_ends[ne - 1], ne, ns, pattern)
                        )
        return matches


def leftmost_longest(hits: list[_RawHit]) -> list[_RawHit]:
    """Select non-overlapping mentions after all boundary and type checks."""
    selected: list[_RawHit] = []
    for hit in hits:
        if not selected or hit.start >= selected[-1].end:
            selected.append(hit)
    return selected


def hide_nested(eligible: list[_RawHit], excluded: list[_RawHit]) -> list[_RawHit]:
    """Drop mentions of the requested types that are part of another name.

    "Ireland" inside "Northern Ireland" is part of another name, so it is left
    out. A longer name that lists several eligible names, such as "Australia
    and New Zealand", keeps them. Both lists are ordered by start offset.

    An unaccented spelling of the wrong type is never linked, so it cannot hide
    a stored name. It still hides the unaccented spellings inside it.
    """
    starts = [hit.start for hit in eligible]
    hidden: set[tuple[int, int]] = set()
    for outer in excluded:
        first = bisect_left(starts, outer.start)
        last = bisect_left(starts, outer.end)
        inner = [hit for hit in eligible[first:last] if hit.end <= outer.end]
        # "and" is also the code of Andorra, so codes do not count as names.
        names = [hit for hit in inner if not hit.code_shaped]
        stored = [hit for hit in names if not hit.folded]
        if max(len(leftmost_longest(names)), len(leftmost_longest(stored))) < 2:
            hidden.update(
                (hit.start, hit.end) for hit in inner if hit.folded or not outer.folded
            )
    return [hit for hit in eligible if (hit.start, hit.end) not in hidden]


__all__ = [
    "PackAutomaton",
    "_RawHit",
    "build_or_get_automaton",
    "hide_nested",
    "invalidate",
    "unaccented_spelling",
]
