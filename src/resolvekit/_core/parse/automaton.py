"""Per-pack matcher for entity surface-form detection.

``PackAutomaton`` builds lazily from ``EntityStore.iter_names()``, matches
against the normalized form of free text, and maps normalized-string spans
back to raw-string offsets via ``normalize_aligned``.  SMALL/LARGE tier gating
ensures a country-only request never forces the city (LARGE) names resident.

A match starts and ends at word boundaries of the raw text, so ``find`` looks up
the text between each pair of boundaries in a table of names. It tries only
the lengths that names with the same first characters have. Chinese, Japanese and
Thai have no spaces between words, so there a match can start or end next to
another letter. ``_word_edges`` has the rules.
"""

from __future__ import annotations

import re
import unicodedata
from array import array
from bisect import bisect_left
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from typing import NamedTuple, cast

from resolvekit._core.parse._store_cache import StoreCache, drop_entries, entries_for
from resolvekit._core.parse.denylist import (
    PHRASES,
    is_word_in_capitals,
    reads_as_phrase,
)
from resolvekit._core.parse.offsets import PUNCTUATION, normalize_aligned
from resolvekit._core.parse.spelling import load_word_lists
from resolvekit._core.store.interface import EntityStore
from resolvekit._core.util.normalization import (
    NormalizationProfile,
    fold_to_ascii,
    straighten_punctuation,
)
from resolvekit._core.util.string_table import PackedStrings, StringTable

# The shared case-sensitive alias channel applies to short codes and acronyms.
_SHORT_ALPHA_MAX_LEN = 3

# How many first characters of a name select the lengths to try at an offset. A
# name uses the longest of these that it has, or its first character alone.
_LONG_HEAD = 5
_SHORT_HEAD = 2

_SPACED_AMPERSAND = re.compile(r"\s+&\s+")
_AMPERSAND = re.compile(r"\s*&(?:amp;)?\s*")
_AND = " and "

# Han, Hiragana and Thai, which are written without spaces between words.
_UNSPACED = (
    "\u2e80-\u2fdf\u3005\u3007\u3021-\u3029\u3038-\u303b\u3400-\u4dbf\u4e00-\u9fff"
    "\uf900-\ufaff\U00020000-\U0003ffff"
    "\u3041-\u309f"
    "\u0e01-\u0e4e"
)
_KATAKANA = "\u30a1-\u30fa\u30fc-\u30ff\u31f0-\u31ff\uff66-\uff9f"

# The offsets at which a name can start or end with a letter on the other side.
# Loanwords in Katakana have no mark between them, so two Katakana letters stay
# together: "タイ" (Thailand) is no part of "タイトル" (title). In Thai, a vowel after
# its consonant, a silent consonant, and the letter after a leading vowel belong to
# the syllable before the offset.
_UNSPACED_EDGE = re.compile(
    rf"(?:(?<=[{_UNSPACED}])|(?=[{_UNSPACED}])"
    rf"|(?<=[{_KATAKANA}])(?![{_KATAKANA}])|(?<![{_KATAKANA}])(?=[{_KATAKANA}]))"
    "(?![\u0e30\u0e32\u0e33\u0e45]|[\u0e01-\u0e2e]\u0e4c)(?<![\u0e40-\u0e44])"
)
# The Arabic "and" is written as part of the word after it.
_ATTACHED_AND = re.compile("(?<!\\w)\u0648[\u064b-\u0652]*(?=[\u0621-\u064a])")


# Unicode categories whose presence at a span boundary indicates the span
# is glued to a word.  L* = letters, N* = numbers, Pc = connector punct.
def _is_word_char(ch: str) -> bool | None:
    cat = unicodedata.category(ch)
    # An enclosing mark makes a symbol, such as the emoji of a key.
    if cat in {"Mn", "Mc"}:
        return None
    return cat[0] in {"L", "N"} or cat == "Pc"


class _WordChars(dict[str, bool | None]):
    """Whether each character seen so far is a word character.

    None stands for a combining mark, which belongs to the character before it.

    Reading a dictionary costs less than a call, and text has few distinct
    characters. The size limit bounds the memory that unusual text can take.
    """

    _MAX_SIZE = 4096

    def __missing__(self, ch: str) -> bool | None:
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
        surface: ``raw[start:end]``, the raw text at this span.
        entity_ids: Entity IDs that share this normalized surface form.
        pack_id: The pack this automaton was built from.
        code_shaped: True when every name row contributing to this pattern
            is a code-shaped alias, a single-case ``alias`` ("AND", "per") whose
            length is at most ``_SHORT_ALPHA_MAX_LEN``. ``gate_span`` uses it for the
            case-sensitive code channel.
        ordinary_word: True when the pattern is also an ordinary word and the
            surface has other capitals than every stored spelling of the name:
            "found" where "Found" is stored.
        stored_names: The normalized names that the surface spells without
            their accents, or with other apostrophes and dashes. Empty when the
            surface is a stored name itself.
        lookup_text: The text to look up in place of the surface, when the two
            differ only in the form of their apostrophes and dashes, or when one of
            them has "&" and the other "and".
        word_in_capitals: True when the surface is an ordinary word among other
            words in capitals: "AND" in "TURKEY AND GREECE".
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
    lookup_text: str | None = None
    word_in_capitals: bool = False

    @property
    def is_phrase(self) -> bool:
        """Whether the surface only holds a name: "New Jersey" is not Jersey."""
        return not self.entity_ids

    @property
    def folded(self) -> bool:
        """Whether the surface is another spelling of the names in ``stored_names``."""
        return bool(self.stored_names)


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
        small_or_full: ``"small"`` or ``"full"``, included in the key.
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


def _head(name: str) -> str:
    """Return the start of *name* under which its length is kept."""
    length = len(name)
    return name[: _LONG_HEAD if length >= _LONG_HEAD else _SHORT_HEAD]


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

    The dictionary is a table of the normalized names with one row for each name of
    an entity, and a parallel side-table has the entity ID of each row. Built from
    store.iter_names(); the build is cached and reused across parse() calls.
    SMALL/LARGE gating mirrors SymSpell: a country-only request never forces the
    city (LARGE) names resident.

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
        # For each head of the names, their lengths as a bit set.
        self._lengths: dict[str, int] = {}
        # For each name, its number of rows with an "&", for a profile that strips it.
        self._ampersands: dict[str, int] = {}
        # Same normalization, but capitals still differ.
        self._cased_profile = profile.model_copy(update={"casefold": False})
        self._build(store, small_prefixes)

    def _build(self, store: EntityStore, small_prefixes: frozenset[str] | None) -> None:
        """Enumerate names and build the table of names and side-tables.

        No string of a row is kept. Many small objects take far more memory than
        their text, and leave gaps that Python cannot give back to the system.
        """
        words = load_word_lists()
        self._owner_ids = PackedStrings()
        # The number of each row's entity ID.
        self._row_owners = array("I")
        spellings: dict[str, set[str]] = {}
        # Track alias casing only for the short keys on which a code and a name
        # could collide.
        # Bundled data stores some ISO codes in lower case ("per" for Peru), so
        # either single case marks a code; mixed case ("KfW") is a name.
        code_keys: set[str] = set()
        noncode: dict[str, set[str]] = {}
        accented_rows = array("I")
        # The stored spellings of each name that is also kept with "and" for its "&".
        self._joined: dict[str, set[str]] = {}
        # The rows of each such name, under the spelling with "and".
        joined: dict[str, list[int]] = {}

        def read_names() -> Iterator[str]:
            owner_ids, row_owners = self._owner_ids, self._row_owners
            lengths_of = self._lengths
            # Many heads have the same lengths. They share one integer.
            shared: dict[int, int] = {}
            last_id: str | None = None
            strips_punctuation = self._profile.strip_punctuation
            ampersands = self._ampersands
            for stored_norm, entity_id, name_kind, value in cast(
                Iterator[tuple[str, str, str, str]],
                store.iter_names(
                    entity_type_prefixes=small_prefixes,
                    with_name_meta=True,
                ),
            ):
                if not stored_norm:
                    continue
                value_norm = stored_norm
                # Older packs keep the punctuation that the profile strips from text.
                if strips_punctuation:
                    if PUNCTUATION.search(value_norm):
                        straight = straighten_punctuation(value_norm)
                        key = normalize_aligned(straight, self._profile)[0]
                        # Without its sign, "ASAP+" would match an ordinary word.
                        # A name with only a curly apostrophe or dash is left as it is.
                        if " " in key and PUNCTUATION.search(straight):
                            value_norm = key
                    if "&" in value:
                        ampersands[value_norm] = ampersands.get(value_norm, 0) + 1
                # Without spaces, "AT&T" would match the text "look at and t".
                if "&" in value and _SPACED_AMPERSAND.search(value):
                    written = _SPACED_AMPERSAND.sub(_AND, value)
                    if strips_punctuation:
                        written = straighten_punctuation(written)
                    written = normalize_aligned(written, self._profile)[0]
                    joined.setdefault(written, []).append(len(row_owners))
                    self._joined.setdefault(written, set()).add(value)
                if not value_norm.isascii():
                    accented_rows.append(len(row_owners))
                # Stores list the names of an entity together, so this drops most
                # repeats.
                if entity_id != last_id:
                    last_id = entity_id
                    owner_ids.append(entity_id)
                row_owners.append(len(owner_ids) - 1)
                if value_norm in words.name_words:
                    spellings.setdefault(value_norm, set()).add(self._cased(value))
                # Most names are longer, so test the length first.
                row_is_code_shaped = (
                    len(value) <= _SHORT_ALPHA_MAX_LEN
                    and name_kind == "alias"
                    and value.isalpha()
                    # Many scripts have no capitals.
                    and value.upper() != value.lower()
                    and value in (value.upper(), value.lower())
                )
                if row_is_code_shaped:
                    code_keys.add(value_norm)
                elif len(value_norm) <= _SHORT_ALPHA_MAX_LEN:
                    noncode.setdefault(value_norm, set()).add(entity_id)
                size = len(value_norm)
                head = _head(value_norm)
                known = lengths_of.get(head, 0)
                if not known >> size & 1:
                    known |= 1 << size
                    lengths_of[head] = shared.setdefault(known, known)
                yield value_norm

        self._names = names = StringTable(read_names())
        # "Johnson and Johnson" for "Johnson & Johnson". A stored name that has the
        # "and" itself keeps its own owners.
        written_out = [
            (name, row) for name in joined if name not in names for row in joined[name]
        ]
        # What is left are the names that have no row of their own.
        self._joined = {name: self._joined[name] for name, _ in written_out}
        for name, row in written_out:
            if not name.isascii():
                accented_rows.append(len(self._row_owners))
            self._row_owners.append(self._row_owners[row])
            head = _head(name)
            self._lengths[head] = self._lengths.get(head, 0) | 1 << len(name)
        names.extend([name for name, _ in written_out])

        self._code_shaped = code_keys - noncode.keys()
        # The owners of each short name that is also a code.
        self._mixed = {
            key: frozenset(noncode[key]) for key in code_keys & noncode.keys()
        }
        # The stored spellings of each name that is an ordinary word. An owner
        # outside the list brought the name from other data, where any capitals link.
        self._spellings = {
            name: stored
            for name, stored in spellings.items()
            if words.name_words[name].issuperset(self._entity_ids(names.find(name)))
        }

        # Phrases that hold a name without meaning it. One that is a stored name
        # itself keeps its owners.
        phrases = dict.fromkeys(
            normalize_aligned(phrase, self._profile)[0] for phrase in PHRASES
        )
        self._phrases = [phrase for phrase in phrases if phrase not in names]
        self._first_phrase = len(names)
        for phrase in self._phrases:
            head = _head(phrase)
            self._lengths[head] = self._lengths.get(head, 0) | 1 << len(phrase)
        names.extend(self._phrases)

        # Text often drops the accents of a name, or types its apostrophes and dashes
        # as the keyboard has them. A spelling that is itself a stored name keeps its
        # own owners, and an ordinary word is left alone.
        # The rows from this one on are such spellings. For each, a row of the name
        # that it stands for.
        self._first_unaccented = len(names)
        self._accented = array("I")

        def typed() -> Iterator[str]:
            for row in accented_rows:
                name = names[row]
                if names.first(name) != row:
                    continue
                # First with its accents ("Côte d'Or"), then without ("Cote d'Or").
                straight = straighten_punctuation(name)
                for spelling in dict.fromkeys((straight, unaccented_spelling(name))):
                    if (
                        spelling is not None
                        and spelling not in words.unaccented
                        and spelling not in names
                    ):
                        head = _head(spelling)
                        self._lengths[head] = self._lengths.get(head, 0) | 1 << len(
                            spelling
                        )
                        self._accented.append(row)
                        yield spelling

        names.extend(list(typed()))

        # The length of the longest name. Bit n of a bit set stands for length n.
        self._longest = max(map(int.bit_length, self._lengths.values()), default=1) - 1

        # For each first character of the names, 2 if it is a name itself, otherwise 0.
        self._first_chars = {head[0]: 0 for head in self._lengths}
        for head in self._lengths:
            if len(head) == 1:
                self._first_chars[head] = 2

    def _cased(self, text: str) -> str:
        return normalize_aligned(text, self._cased_profile)[0]

    def _accented_names(self, rows: list[int]) -> tuple[str, ...]:
        """Return the names that the other spelling in *rows* stands for."""
        first = self._first_unaccented
        return tuple(self._names.at([self._accented[row - first] for row in rows]))

    def _entity_ids(self, rows: list[int]) -> list[str]:
        owners = self._row_owners
        return self._owner_ids.at([owners[row] for row in rows])

    @property
    def pattern_count(self) -> int:
        """Number of unique surface patterns, unaccented spellings included."""
        return len(set(self._names)) - len(self._phrases)

    def find(self, raw: str, *, overlapping: bool = False) -> list[_RawHit]:
        """Detect surface forms in raw text, returning raw-offset hits.

        Normalizes raw with this pack's profile (offset-aligned), looks up the
        normalized spans whose RAW text starts and ends at a word boundary, and
        maps each match back to raw offsets. Each hit carries
        (start, end, surface=raw[start:end], entity_ids).

        Args:
            raw: Free-text input string in its original (un-normalized) form.
            overlapping: Keep overlapping hits, so that the caller can filter by
                type before leftmost-longest selection. The phrases that only hold
                a name are among them, without entity IDs.

        Returns:
            List of :class:`_RawHit` instances ordered by match position.
        """
        if not raw or not self._names:
            return []

        edges = _word_edges(raw)
        matches = self._matches(raw, edges)
        as_typed = {match[:2] for match in matches}
        straight = straighten_punctuation(raw)
        if straight != raw:
            # Each character stands for one of *raw*, so the offsets are the same.
            # A name that is stored as typed keeps its own owners.
            matches += [
                match
                for match in self._matches(straight, edges)
                if match[:2] not in as_typed
            ]
        # The names that the text writes with "&" for "and", with the "and".
        written_out: dict[tuple[int, int], str] = {}
        if "&" in raw:
            found = {match[:2] for match in matches}
            text, origins = _with_and(straight)
            for first, neg_last, ne, ns, name, rows in self._matches(
                text, _word_edges(text)
            ):
                start, end = origins[first], origins[-neg_last - 1] + 1
                # Both ends are characters of the raw text, around an "&".
                if start < 0 or end <= 0 or "&" not in raw[start:end]:
                    continue
                if (start, -end) not in found:
                    matches.append((start, -end, ne, ns, name, rows))
                    written_out[start, -end] = text[first:-neg_last]

        hits: list[_RawHit] = []
        for start, neg_end, _, _, name, rows in sorted(matches):
            end = -neg_end
            lookup_text = written_out.get((start, neg_end))
            # A name may be stored without the bracket that closes its acronym.
            if raw[end : end + 1] == ")" and raw.rfind("(", start, end) > raw.rfind(
                ")", start, end
            ):
                end += 1
                lookup_text = lookup_text and f"{lookup_text})"
            surface = raw[start:end]
            if self._first_phrase <= rows[0] < self._first_unaccented:
                if reads_as_phrase(surface):
                    hits.append(_RawHit(start, end, surface, [], self._pack_id))
                continue
            stored_names: tuple[str, ...] = ()
            owner_rows = rows
            if rows[0] < self._first_unaccented:
                if (start, neg_end) not in as_typed and lookup_text is None:
                    stored_names = (name,)
                    lookup_text = straight[start:end]
                elif len(values := self._joined.get(name, ())) == 1:
                    # The span leaves out the last full stop of "Works, Inc.".
                    (lookup_text,) = values
            else:
                stored_names = self._accented_names(rows)
                # Several stored names are looked up together, so none is preferred.
                if lookup_text is None and [name] == [
                    straighten_punctuation(n) for n in stored_names
                ]:
                    lookup_text = stored_names[0]
                owner_rows = [
                    row for stored in stored_names for row in self._names.find(stored)
                ]
            if (
                self._ampersands
                and PUNCTUATION.search(surface)
                and "&" not in unicodedata.normalize("NFKC", surface)
                and len(owner_rows)
                == sum(self._ampersands.get(n, 0) for n in stored_names or (name,))
            ):
                # A comma does not stand for an "&": "Johnson, Johnson, and Smith".
                continue
            spellings = self._spellings.get(name)
            hits.append(
                _RawHit(
                    start=start,
                    end=end,
                    surface=surface,
                    entity_ids=self._entity_ids(owner_rows),
                    pack_id=self._pack_id,
                    code_shaped=name in self._code_shaped,
                    noncode_owners=self._mixed.get(name),
                    ordinary_word=spellings is not None
                    and self._cased(surface) not in spellings,
                    stored_names=stored_names,
                    lookup_text=lookup_text,
                    word_in_capitals=is_word_in_capitals(raw, start, end),
                )
            )

        if overlapping:
            return hits
        return [hit for hit in leftmost_longest(hits) if not hit.is_phrase]

    def _matches(
        self, text: str, edges: _WordEdges
    ) -> list[tuple[int, int, int, int, str, list[int]]]:
        """Return the names in *text*, in no set order.

        Each is ``(raw start, -raw end, normalized end, normalized start, name, rows)``,
        so sorting puts the longest name at each raw offset first.
        A span is dropped when *edges* has it glued to the text around it.
        """
        normalized, raw_starts, raw_ends = normalize_aligned(text, self._profile)
        # Normalized characters can share a raw one ("ß" gives "ss"), so test
        # every normalized offset, for starts and for ends.
        lengths_of = self._lengths.get
        first_chars = self._first_chars
        before, after, spaced = edges
        starts = [
            (ns, wanted)
            for ns, ch in enumerate(normalized)
            if ch in first_chars
            and not before[raw_starts[ns]]
            and (
                wanted := first_chars[ch]
                | lengths_of(normalized[ns : ns + _SHORT_HEAD], 0)
                | lengths_of(normalized[ns : ns + _LONG_HEAD], 0)
            )
        ]
        if not starts:
            return []
        ends = [ne for ne, end in enumerate(raw_ends, 1) if not after[end]]

        rows_of = self._names.find
        matches: list[tuple[int, int, int, int, str, list[int]]] = []
        # Bit n is set when a name of n characters from the current start would end
        # at a word boundary. Longer names than any stored are left out. Going
        # backwards, each start moves the bits up and adds the ends before them.
        all_lengths = (2 << self._longest) - 1
        reachable = 0
        previous = len(normalized)
        for ns, wanted in reversed(starts):
            reachable = reachable << min(previous - ns, self._longest) & all_lengths
            previous = ns
            while ends and ends[-1] > ns:
                if (length := ends.pop() - ns) <= self._longest:
                    reachable |= 1 << length
            lengths = wanted & reachable
            while lengths:
                lowest = lengths & -lengths
                lengths ^= lowest
                ne = ns + lowest.bit_length() - 1
                name = normalized[ns:ne]
                rows = rows_of(name)
                if not rows:
                    continue
                start, end = raw_starts[ns], raw_ends[ne - 1]
                if (
                    spaced is not None
                    and _needs_space(name)
                    and (spaced[start - 1] or spaced[end])
                ):
                    continue
                matches.append((start, -end, ne, ns, name, rows))
        return matches


def _with_and(raw: str) -> tuple[str, list[int]]:
    """Return *raw* with "and" for each "&", and where each character comes from.

    A character of an "and" that is put in comes from -1.
    """
    parts: list[str] = []
    origins: list[int] = []
    end = 0
    for sign in _AMPERSAND.finditer(raw):
        parts += raw[end : sign.start()], _AND
        origins += [*range(end, sign.start()), *[-1] * len(_AND)]
        end = sign.end()
    parts.append(raw[end:])
    origins += range(end, len(raw))
    return "".join(parts), origins


def _glued(raw: str) -> list[bool | None]:
    """Return whether each character of *raw* is part of a word.

    These are letters, digits and connector punctuation. A combining mark counts as
    the character that carries it.
    """
    glued = [*map(_WORD_CHARS.__getitem__, raw)]
    if None in glued:
        before: bool | None = False
        for index, is_word in enumerate(glued):
            if is_word is None:
                glued[index] = before
            else:
                before = is_word
    # The end of the text is a boundary. So is its start, read as glued[-1].
    glued.append(False)
    return glued


class _WordEdges(NamedTuple):
    """Where the names in a text can start and end.

    Attributes:
        before: For each offset, whether the text before it is part of the same word.
        after: For each offset, whether the text after it is part of the same word.
        spaced: What ``_glued`` gives for a text with a script without spaces, whose
            offsets between two letters can be edges too. None for other texts.
    """

    before: Sequence[bool | None]
    after: Sequence[bool | None]
    spaced: Sequence[bool | None] | None


def _word_edges(raw: str) -> _WordEdges:
    """Return the offsets of *raw* at which a name can start or end.

    A name starts and ends where a word does. It can also start after an attached
    Arabic "and", and start or end inside text that has no spaces between words.
    No name ends before a combining mark.
    """
    glued = _glued(raw)
    before, after = [False, *glued[:-1]], glued
    if raw.isascii():
        return _WordEdges(before, after, None)
    for attached in _ATTACHED_AND.finditer(raw):
        before[attached.end()] = False
    edges = [
        edge.start()
        for edge in _UNSPACED_EDGE.finditer(raw)
        if edge.start() < len(raw) and _WORD_CHARS[raw[edge.start()]] is not None
    ]
    if not edges:
        return _WordEdges(before, after, None)
    after = glued.copy()
    for offset in edges:
        before[offset] = after[offset] = False
    return _WordEdges(before, after, glued)


def _needs_space(name: str) -> bool:
    """Whether *name* is too short to be read inside text without spaces.

    A single character is part of many words, and so is a short code: "IT" in
    "IT企業" is the ordinary abbreviation.
    """
    return len(name) == 1 or (len(name) <= _SHORT_ALPHA_MAX_LEN and name.isascii())


def leftmost_longest(hits: list[_RawHit]) -> list[_RawHit]:
    """Select non-overlapping mentions after all boundary and type checks."""
    selected: list[_RawHit] = []
    for hit in hits:
        if not selected or hit.start >= selected[-1].end:
            selected.append(hit)
    return selected


def _are_several_names(hits: list[_RawHit]) -> bool:
    """Tell whether at least two of *hits* are names that do not overlap.

    "and" is also the code of Andorra, so codes do not count.
    """
    names = [hit for hit in hits if not hit.code_shaped]
    stored = [hit for hit in names if not hit.folded]
    return max(len(leftmost_longest(names)), len(leftmost_longest(stored))) > 1


def without_ended_lists(
    hits: list[_RawHit], has_ended: Callable[[tuple[str, ...]], bool]
) -> list[_RawHit]:
    """Drop the names of ended entities that list several others.

    "Serbia and Montenegro" gives way to "Serbia" and "Montenegro" once the state of
    that name has ended. "South Yemen" stays, because it holds one name, and so does
    "Kitale Clinic (KC Centre)" when both parts are names of the same entity.

    Args:
        hits: Mentions ordered by start offset.
        has_ended: Tells whether none of the entities with these IDs exists on the
            date of the text. Asked only about names that list several, and their parts.
    """
    starts = [hit.start for hit in hits]

    def gives_way(outer: _RawHit) -> bool:
        nearby = hits[bisect_left(starts, outer.start) : bisect_left(starts, outer.end)]
        others = [
            hit
            for hit in nearby
            if hit.end <= outer.end and set(outer.entity_ids).isdisjoint(hit.entity_ids)
        ]
        return (
            len(others) > 1
            and _are_several_names(others)
            and has_ended(tuple(outer.entity_ids))
            and _are_several_names(
                [hit for hit in others if not has_ended(tuple(hit.entity_ids))]
            )
        )

    return [hit for hit in hits if not gives_way(hit)]


def hide_nested(eligible: list[_RawHit], excluded: list[_RawHit]) -> list[_RawHit]:
    """Drop mentions of the requested types that are part of another name.

    "Ireland" inside "Northern Ireland" is part of another name, so it is left
    out. A longer name that lists several eligible names, such as "Australia
    and New Zealand", keeps them. Both lists are ordered by start offset.

    An unaccented spelling of the wrong type is never linked, so it cannot hide
    a stored name. It still hides the unaccented spellings inside it.

    A phrase without owners hides every name in it but one: the name that it starts
    with, when that one overlaps the name that the phrase is listed for. "上海" is
    such a name in "上海地", which is listed for "海地".
    """
    starts = [hit.start for hit in eligible]
    hidden: set[tuple[int, int]] = set()
    for outer in excluded:
        first = bisect_left(starts, outer.start)
        last = bisect_left(starts, outer.end)
        inner = [hit for hit in eligible[first:last] if hit.end <= outer.end]
        if outer.is_phrase:
            hidden.update(
                (hit.start, hit.end)
                for hit in inner
                if hit.start > outer.start
                or not any(hit.start < o.start < hit.end < o.end for o in inner)
            )
            continue
        if not _are_several_names(inner):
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
    "without_ended_lists",
]
