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
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from functools import cached_property
from itertools import chain, pairwise, product
from operator import attrgetter
from typing import NamedTuple, cast

from resolvekit._core.parse._store_cache import StoreCache, drop_entries, entries_for
from resolvekit._core.parse.denylist import (
    PHRASES,
    is_name_in_other_language,
    is_word_in_capitals,
    reads_as_phrase,
    stands_for_other,
)
from resolvekit._core.parse.offsets import PUNCTUATION, normalize_aligned
from resolvekit._core.parse.readings import ARABIC, Reading, SourceText, without_unseen
from resolvekit._core.parse.spelling import load_word_lists
from resolvekit._core.parse.written_forms import WrittenForms
from resolvekit._core.store.interface import EntityStore
from resolvekit._core.util.name_words import ABBREVIATIONS, are_initials
from resolvekit._core.util.normalization import (
    NormalizationProfile,
    fold_to_keyboard,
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
_AND = " and "
_OF = re.compile(r"\bof\b", re.IGNORECASE)
# What can stand between the items of a list.
_ITEM_GAP = re.compile(r"[-\u2010-\u2015/,\n]")

# "EE. UU.", which text also has without the space.
_SPACED_INITIALS = re.compile(r"(?:\w{1,3}\. )+\w{1,3}\.")
# The words that text abbreviates in a name. resolve() needs no form for "Papua N.
# Guinea", because it searches the full text.
_ABBREVIATED = {
    **{
        word: tuple(
            short.capitalize()
            for short, words in ABBREVIATIONS.items()
            if word in words and short != "isl"
        )
        for word in chain.from_iterable(ABBREVIATIONS.values())
    },
    **dict.fromkeys(("new", "northern"), ("N",)),
    "southern": ("S",),
    "eastern": ("E",),
    "western": ("W",),
}
_LONG_WORD = re.compile(
    rf"\b(?ai:{'|'.join(sorted(_ABBREVIATED, key=len, reverse=True))})\b(?!-)"
)
_MOST_ABBREVIATIONS = 3
_POINT_STOP = re.compile(r"(?<=\b[NSEW])\.(?= )")
# What stands between the names of two rows, or of two cells of a pasted table: any
# white space but a single space.
_ROW_GAP = re.compile(r"(?=[. ]*(?:[^\S \xa0]|\s\s))[.\s]*")
# "-Bis." in "Guinea-Bis.".
_CUT_LAST_PART = re.compile(r"(-\w+)\.")
# The Chinese and Japanese word for language after a country, which then is part of the
# name of a language: "中国语" and "英国英语". It can also begin another word, such as
# "语言" (language), "语境" (context) and "语气" (tone). The words are those of jieba and
# IPADIC that can follow a country. The inner lookaheads keep "日本語音声" (Japanese
# audio) and "日本語出来る" (can speak Japanese) as languages. "语文" is a word only after
# "国", because "意大利语文学" is literature in Italian.
_LANGUAGE = re.compile(
    r"(?:(?<=(\w)国)\1)?[语語](?!"
    r"[言境气氣気锋鋒带帶りる]"
    r"|音(?![声聲乐樂译譯])|[调調](?![查研整])|[录録錄](?![音像取])"
    r"|出(?![来來版现現力身])|速(?!成)|声(?!明)|委(?![员員])|聊(?!天)"
    r"|塞|重心|焉不|无伦|無倫|不惊人|不驚人|惊四|驚四"
    r"|(?<=[国國]语)文(?![学法字献]))"
)
# "League of Arab States (LAS)".
_END_ACRONYM = re.compile(r"(.*\S)\s*\(([^\W\d_]{2,})\)")
# An invisible hyphen inside a word.
_SOFT_HYPHEN = "\u00ad"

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
            "found" where "Found" is stored. The name of a place is an ordinary word
            when its last word has no capital: "La réunion" is a meeting. "3M" is one
            in any capitals, because most sentences mean three million.
        stored_names: The normalized names that the surface spells without
            their accents, or with other apostrophes and dashes. Empty when the
            surface is a stored name itself.
        lookup_text: The text to look up in place of the surface, when the two
            differ only in the form of their apostrophes and dashes, or when one of
            them has "&" and the other "and".
        word_in_capitals: True when the surface is an ordinary word among other
            words in capitals: "AND" in "TURKEY AND GREECE". Also for "CAN" in "la CAN
            2019", which stands for something else.
        in_other_language: True when the surface is an ordinary word that is a name in
            the language of the text: "Island" in "Die Regierung von Island".
        is_word: True when the surface is a code that the text does not show to be
            one: "IT" in "our IT team". Only a custom capability can link it.
        stands_for: The stored names that the surface abbreviates, each with an owner:
            "South Africa" and "Southern Africa" for "S. Africa".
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
    in_other_language: bool = False
    is_word: bool = False
    stands_for: tuple[tuple[str, str], ...] = ()

    @property
    def is_phrase(self) -> bool:
        """Whether the surface only holds a name: "New Jersey" is not Jersey."""
        return not self.entity_ids

    @property
    def folded(self) -> bool:
        """Whether the surface is another spelling of the names in ``stored_names``."""
        return bool(self.stored_names)


# What ``PackAutomaton._matches`` returns for a name.
type _Match = tuple[int, int, int, int, str, list[int]]

# How many offsets to look at before asking whether the time is over.
_STARTS_BETWEEN_CHECKS = 4096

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
    country_types: frozenset[str] = frozenset(),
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
        country_types: Passed to :class:`PackAutomaton`.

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
        country_types,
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
            country_types=country_types,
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


def _respelled(name: str) -> str | None:
    """Return a stored name as text also spells it, or None.

    A proper name loses its hyphens: "Guinea-Bissau". Its last part has a capital,
    unlike in "high-income". A name with a shorter part at either end is left out,
    because "A-Mark" would match the text "a mark". Two capitals can come first, as
    in "UN-Habitat".
    """
    if ". " in name and _SPACED_INITIALS.fullmatch(name):
        return name.replace(" ", "")
    if "-" not in name:
        return None
    first, _, rest = name.partition("-")
    last = rest.rpartition("-")[2]
    if (
        min(len(first) + (len(first) > 1 and first.isupper()), len(last))
        < _SHORT_ALPHA_MAX_LEN
        or not first[-1].isalpha()
        or not last[0].isupper()
    ):
        return None
    return name.replace("-", " ")


def _shortened(name: str) -> Iterator[tuple[str, int]]:
    """Yield a stored name with abbreviated words, and how many: "N. Mariana Is."."""
    words = [word for word in _LONG_WORD.finditer(name) if word[0][0].isupper()]
    if not words or len(words) > _MOST_ABBREVIATIONS:
        return
    for picks in product(*(("", *_ABBREVIATED[word[0].casefold()]) for word in words)):
        count = sum(map(bool, picks))
        # Something else has to be left: "N. Is." is no name.
        if not count or count == len(name.split()):
            continue
        parts, at = [], 0
        for word, short in zip(words, picks, strict=True):
            if short:
                parts += (name[at : word.start()], f"{short}.")
                at = word.end()
        yield "".join([*parts, name[at:]]), count


def unaccented_spelling(name: str) -> str | None:
    """Return the normalized *name* as typed without its accents.

    None when the name has no accents, is in a script other than Latin and Arabic, or is
    so short that its unaccented form would read as a code.
    """
    if len(name) <= _SHORT_ALPHA_MAX_LEN or name.isascii():
        return None
    return fold_to_keyboard(name)


class PackAutomaton:
    """Dictionary of surface forms + side-table for one pack (per tier group).

    The dictionary is a table of the normalized names with one row for each name of
    an entity, and a parallel side-table has the entity ID of each row. Built from
    store.iter_names(); the build is cached and reused across parse() calls.
    A request for countries alone does not load the names of cities (LARGE).

    Args:
        store: Entity data store to enumerate surface forms from.
        profile: Normalization profile for this pack; used both to build
            the pattern set and to normalize query text at match time.
        pack_id: Pack identifier carried through to ``_RawHit.pack_id``.
        small_prefixes: When provided, only entity types starting with one
            of these prefixes are enumerated (SMALL tier).  ``None``
            enumerates all (full build).
        country_types: Entity types that are countries. See ``ParsePolicy``.
    """

    def __init__(
        self,
        *,
        store: EntityStore,
        profile: NormalizationProfile,
        pack_id: str,
        small_prefixes: frozenset[str] | None,
        country_types: frozenset[str] = frozenset(),
    ) -> None:
        self._profile = profile
        self._pack_id = pack_id
        # For each head of the names, their lengths as a bit set.
        self._lengths: dict[str, int] = {}
        # For each name, its number of rows with an "&", for a profile that strips it.
        self._ampersands: dict[str, int] = {}
        # Same normalization, but capitals still differ.
        self._cased_profile = profile.model_copy(update={"casefold": False})
        self._build(store, small_prefixes, country_types)

    def _build(
        self,
        store: EntityStore,
        small_prefixes: frozenset[str] | None,
        country_types: frozenset[str],
    ) -> None:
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
        # The other spellings of stored names, as text writes them: with "and" for "&",
        # without hyphens, or abbreviated. For each, the stored names and their rows.
        self._joined: dict[str, list[tuple[str, int]]] = {}
        # The abbreviated ones among them, with their full stops, and how many
        # abbreviations each has.
        self._shortened: dict[str, tuple[str, int]] = {}
        # Names that end in a bracket with an acronym: the name before it, the acronym,
        # and the row.
        before_acronym: list[tuple[str, str, int]] = []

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
                for written in self._other_spellings(value):
                    self._joined.setdefault(written, []).append(
                        (value, len(row_owners))
                    )
                if (
                    value.endswith(")")
                    and (parts := _END_ACRONYM.fullmatch(value))
                    and parts[2].isupper()
                ):
                    before_acronym.append((parts[1], parts[2], len(row_owners)))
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
                if "-" in value:
                    hyphenated.append(len(row_owners) - 1)
                yield value_norm

        hyphenated = array("I")
        self._names = names = StringTable(read_names())
        self._countries = (
            {
                entity_id
                for _, entity_id, *_ in store.iter_names(
                    entity_type_prefixes=country_types, with_name_meta=True
                )
            }
            if country_types
            else set()
        )
        # A stored name that is spelled in the same way keeps its own owners.
        self._joined = {
            name: stored for name, stored in self._joined.items() if name not in names
        }
        for name, (short, _) in [*self._shortened.items()]:
            if name not in self._joined:
                del self._shortened[name]
                continue
            # "N Hill" is also the name that is stored as "N. Hill".
            self._joined[name] += [(short, row) for row in names.find(self._key(short))]
        written_out = [
            (name, row) for name, stored in self._joined.items() for _, row in stored
        ]
        written_out += self._without_acronyms(before_acronym)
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

        def held_by(listed: dict[str, frozenset[str]]) -> set[str]:
            return {
                word
                for word, owners in listed.items()
                if owners.issuperset(self._entity_ids(names.find(word)))
            }

        self._place_words = held_by(words.place_words)
        self._other_uses = held_by(words.other_uses)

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
                        and self._can_be_folded(spelling, names.find(name))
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

        # The rows of the names with a hyphen, and of the same names without their
        # accents, sorted by name.
        with_hyphen = set(hyphenated)
        hyphenated.extend(
            number
            for number, row in enumerate(self._accented, self._first_unaccented)
            if row in with_hyphen
        )
        self._hyphenated = array("I", sorted(hyphenated, key=names.__getitem__))

        # The length of the longest name. Bit n of a bit set stands for length n.
        self._longest = max(map(int.bit_length, self._lengths.values()), default=1) - 1

        # For each first character of the names, 2 if it is a name itself, otherwise 0.
        self._first_chars = {head[0]: 0 for head in self._lengths}
        for head in self._lengths:
            if len(head) == 1:
                self._first_chars[head] = 2

    def _key(self, text: str) -> str:
        if self._profile.strip_punctuation:
            text = straighten_punctuation(text)
        return normalize_aligned(text, self._profile)[0]

    def _other_spellings(self, name: str) -> set[str]:
        """Return the keys of what text writes for a stored name."""

        key = self._key
        # Without spaces, "AT&T" would match the text "look at and t".
        if "&" in name and _SPACED_AMPERSAND.search(name):
            other = _SPACED_AMPERSAND.sub(_AND, name)
        else:
            other = _respelled(name)
            if other is None and not _LONG_WORD.search(name):
                return set()
        keys = set() if other is None else {key(other)}
        for shortened, count in chain(_shortened(name), _shortened(other or "")):
            # "N. Korea", "N Korea" and "N.Korea".
            for written in {
                shortened,
                _POINT_STOP.sub("", shortened),
                shortened.replace(". ", "."),
            }:
                spelled = key(written)
                self._shortened.setdefault(spelled, (shortened, count))
                keys.add(spelled)
        return keys

    def _without_acronyms(
        self, names: list[tuple[str, str, int]]
    ) -> Iterator[tuple[str, int]]:
        """Yield the key and the row of each name without the acronym in its bracket.

        The bracket has the initials of the name, or another name of its entity. In
        "Caribbean & Central America (DAC)" it tells who defines the region. The text
        without it is looked up as typed, so resolve() gives the same answer.
        """
        for name, acronym, row in names:
            key = self._key(name)
            if key in self._names or key in self._joined:
                continue
            owner = self._entity_ids([row])
            owners = self._entity_ids(self._names.find(self._key(acronym)))
            if are_initials(acronym, name) or owner[0] in owners:
                yield key, row

    def _cased(self, text: str) -> str:
        return normalize_aligned(text, self._cased_profile)[0]

    def _accented_names(self, rows: list[int]) -> tuple[str, ...]:
        """Return the names that the other spelling in *rows* stands for."""
        first = self._first_unaccented
        return tuple(self._names.at([self._accented[row - first] for row in rows]))

    def _owner_rows(self, rows: list[int]) -> list[int]:
        """Return the rows that have the owners of the name in *rows*."""
        if rows[0] < self._first_unaccented:
            return rows
        return [
            row for name in self._accented_names(rows) for row in self._names.find(name)
        ]

    def _can_be_folded(self, name: str, rows: list[int]) -> bool:
        """Whether a text can have *name* in place of the stored name in *rows*.

        One Arabic word can, only if it is the name of a country.
        """
        return (
            " " in name
            or not ARABIC.search(name)
            or not self._countries.isdisjoint(self._entity_ids(rows))
        )

    def _entity_ids(self, rows: list[int]) -> list[str]:
        owners = self._row_owners
        return self._owner_ids.at([owners[row] for row in rows])

    @property
    def pattern_count(self) -> int:
        """Number of unique surface patterns, unaccented spellings included."""
        return len(set(self._names)) - len(self._phrases)

    def find(
        self,
        source: SourceText | str,
        *,
        overlapping: bool = False,
        expired: Callable[[], bool] = lambda: False,
    ) -> list[_RawHit]:
        """Detect surface forms in raw text, returning raw-offset hits.

        Normalizes raw with this pack's profile (offset-aligned), looks up the
        normalized spans whose RAW text starts and ends at a word boundary, and
        maps each match back to raw offsets. Each hit carries
        (start, end, surface=raw[start:end], entity_ids).

        Args:
            source: Free-text input in its original (un-normalized) form.
            overlapping: Keep overlapping hits, so that the caller can filter by
                type before leftmost-longest selection. The phrases that only hold
                a name are among them, without entity IDs.
            expired: Whether to stop, asked again and again during the search. The
                result then has only some of the names.

        Returns:
            List of :class:`_RawHit` instances ordered by match position.
        """
        source = SourceText(source) if isinstance(source, str) else source
        raw, straight = source.raw, source.straight
        if not raw or not self._names:
            return []

        edges = _word_edges(raw)
        matches = self._matches(raw, edges, expired)
        as_typed = {match[:2] for match in matches}
        if straight != raw:
            # Each character stands for one of *raw*, so the offsets are the same.
            # A name that is stored as typed keeps its own owners.
            matches += [
                match
                for match in self._matches(straight, edges, expired)
                if match[:2] not in as_typed
            ]
        # The names that another reading of the text has, as they are in it.
        written_out: dict[tuple[int, int], str] = {}
        found = {match[:2] for match in matches}
        for reading in source.others():
            if expired():
                break
            for match, text in self._matches_in(reading, straight, expired):
                if reading is source.folded_arabic and not self._can_be_folded(
                    match[4], self._owner_rows(match[5])
                ):
                    continue
                if match[:2] not in found:
                    found.add(match[:2])
                    matches.append(match)
                    written_out[match[:2]] = text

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
            if raw[end : end + 1] == _SOFT_HYPHEN and raw[end + 1 : end + 2].isalpha():
                continue
            surface = raw[start:end]
            if self._first_phrase <= rows[0] < self._first_unaccented:
                if reads_as_phrase(surface):
                    hits.append(_RawHit(start, end, surface, [], self._pack_id))
                continue
            owner_rows = self._owner_rows(rows)
            if (language := _LANGUAGE.match(raw, end)) and (
                self._countries.intersection(self._entity_ids(owner_rows))
            ):
                end = language.end()
                hits.append(_RawHit(start, end, raw[start:end], [], self._pack_id))
                continue
            if cut_end := self._end_of_cut_name(straight, start, end, owner_rows):
                hits.append(
                    _RawHit(start, cut_end, raw[start:cut_end], [], self._pack_id)
                )
                continue
            stored_names: tuple[str, ...] = ()
            stands_for: tuple[tuple[str, str], ...] = ()
            if (shortened := self._shortened.get(name)) is not None:
                lookup_text, count = shortened
                if source.count_abbreviations(start, end) < count:
                    continue
                if lookup_text[-1] == "." == raw[end : end + 1]:
                    end += 1
                    surface = raw[start:end]
                stands_for = tuple(
                    zip(
                        [stored for stored, _ in self._joined[name]],
                        self._entity_ids([row for _, row in self._joined[name]]),
                        strict=True,
                    )
                )
            elif rows[0] < self._first_unaccented:
                if (start, neg_end) not in as_typed and lookup_text is None:
                    stored_names = (name,)
                    lookup_text = straight[start:end]
                elif joined := self._joined.get(name):
                    stored = {value for value, _ in joined}
                    # "un habitat" is no way to write "UN-Habitat".
                    if name.find(" ") == _SHORT_HEAD and not any(
                        without_unseen(surface).startswith(value[:_SHORT_HEAD])
                        for value in stored
                    ):
                        continue
                    # The span leaves out the last full stop of "Works, Inc.".
                    if len(stored) == 1 or len(set(self._entity_ids(rows))) == 1:
                        lookup_text = min(stored)
            else:
                stored_names = self._accented_names(rows)
                same = [n for n in stored_names if straighten_punctuation(n) == name]
                # Several names with other marks are looked up together.
                if lookup_text is None and len(same) == 1:
                    [lookup_text] = same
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
            entity_ids = self._entity_ids(owner_rows)
            hits.append(
                _RawHit(
                    start=start,
                    end=end,
                    surface=surface,
                    entity_ids=entity_ids,
                    pack_id=self._pack_id,
                    code_shaped=name in self._code_shaped - self._other_uses,
                    noncode_owners=self._mixed.get(name),
                    ordinary_word=name in self._other_uses
                    or (spellings is not None and self._cased(surface) not in spellings)
                    or (
                        not self._place_words.isdisjoint(stored_names or (name,))
                        and surface.split()[-1].islower()
                    ),
                    stored_names=stored_names,
                    lookup_text=lookup_text,
                    word_in_capitals=is_word_in_capitals(raw, start, end)
                    or stands_for_other(raw, start, end, entity_ids),
                    in_other_language=is_name_in_other_language(raw, start, end),
                    stands_for=stands_for,
                )
            )

        hits = _without_joined_items(hits)
        if overlapping:
            return hits
        return [hit for hit in leftmost_longest(hits) if not hit.is_phrase]

    @cached_property
    def _forms(self) -> WrittenForms:
        return WrittenForms(self._names, self._first_phrase)

    def find_forms(self, source: SourceText, hits: list[_RawHit]) -> list[_RawHit]:
        """Find the stored names whose words the text has in another form or order.

        "Korea (Republic of)" is found for "Republic of Korea". Such a hit is a
        question for ``resolve()``, so it is ``folded``. Hits can overlap.

        Args:
            source: The text.
            hits: What :meth:`find` returns for it, overlapping hits included.
        """
        known = {(hit.start, hit.end) for hit in hits}
        found = []
        for form in self._forms.find(source, known):
            span = source.plain.span(form.start, form.end)
            if (
                span is None
                or span in known
                or source.count_abbreviations(*span) < form.abbreviations
                or _is_list(hits, *span, source.raw)
            ):
                continue
            surface = source.raw[slice(*span)]
            names = tuple(self._names.at(form.rows))
            # As in find(), a comma does not stand for the "&" of "Johnson & Johnson".
            if "," in surface and not self._ampersands.keys().isdisjoint(names):
                continue
            found.append(
                _RawHit(
                    *span,
                    surface=surface,
                    entity_ids=self._entity_ids(form.rows),
                    pack_id=self._pack_id,
                    stored_names=names,
                    lookup_text=surface,
                    word_in_capitals=is_word_in_capitals(source.raw, *span),
                )
            )
        return found

    def _end_of_cut_name(
        self, text: str, start: int, end: int, owner_rows: list[int]
    ) -> int | None:
        """Return where the name of another entity ends that is cut short after *end*.

        "Guinea" in "Guinea-Bis." is part of "Guinea-Bissau", so the end is that of
        "Guinea-Bis". None for "Bosnia-Herz.", because "Bosnia" and
        "Bosnia-Herzegovina" have the same owner. None for "Kenya-Uganda." too, because
        "Uganda" is a name.
        """
        cut = _CUT_LAST_PART.match(text, end)
        if cut is None:
            return None
        key = self._key(text[start:end] + cut[1])
        if key in self._names or self._key(cut[1][1:]) in self._names:
            return None
        rows = self._hyphenated
        owners = set(self._entity_ids(owner_rows))
        for at in range(bisect_left(rows, key, key=self._names.__getitem__), len(rows)):
            name = self._names[rows[at]]
            if not name.startswith(key):
                return None
            if name[len(key)].isalpha() and owners.isdisjoint(
                self._entity_ids(self._owner_rows([rows[at]]))
            ):
                return cut.end(1)
        return None

    def _matches_in(
        self, reading: Reading, raw: str, expired: Callable[[], bool]
    ) -> Iterator[tuple[_Match, str]]:
        """Yield the names that only *reading* has, with their text in it."""
        text = reading.text
        for first, neg_last, ne, ns, name, rows in self._matches(
            text, _word_edges(text), expired
        ):
            written = text[first:-neg_last]
            span = reading.span(first, -neg_last)
            # The same text is no other reading. The one around it was only cut.
            if span is not None and written != raw[slice(*span)]:
                yield (span[0], -span[1], ne, ns, name, rows), written

    def _matches(
        self, text: str, edges: _WordEdges, expired: Callable[[], bool]
    ) -> list[_Match]:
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
        if not starts or expired():
            return []
        ends = [ne for ne, end in enumerate(raw_ends, 1) if not after[end]]

        rows_of = self._names.find
        matches: list[_Match] = []
        # Bit n is set when a name of n characters from the current start would end
        # at a word boundary. Longer names than any stored are left out. Going
        # backwards, each start moves the bits up and adds the ends before them.
        all_lengths = (2 << self._longest) - 1
        reachable = 0
        previous = len(normalized)
        for count, (ns, wanted) in enumerate(reversed(starts), 1):
            if not count % _STARTS_BETWEEN_CHECKS and expired():
                break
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


def _without_joined_items(hits: list[_RawHit]) -> list[_RawHit]:
    """Leave out the names whose comma separates two other names of a list.

    "Korea, Democratic Republic" is a name, and "Korea, Democratic Republic of the
    Congo" holds "Korea" and a longer one. *hits* are in order of their start.
    """
    if not any("," in hit.surface for hit in hits):
        return hits
    joined = set()
    starts = {hit.start for hit in hits if not hit.is_phrase}
    names = {(hit.start, hit.end) for hit in hits if not hit.is_phrase}
    # "Korea, Dem. Rep. of" can be found with and without "of".
    ends: defaultdict[int, set[int]] = defaultdict(set)
    for hit in hits:
        if "," in hit.surface and not hit.is_phrase:
            ends[hit.start].add(hit.end)
    for at, hit in enumerate(hits):
        if "," not in hit.surface or hit.is_phrase:
            continue
        for later in range(at + 1, len(hits)):
            other = hits[later]
            if other.start >= hit.end:
                break
            before = hit.surface[: other.start - hit.start].rstrip()
            if (
                other.end > hit.end
                and not other.is_phrase
                and before.endswith(",")
                and (hit.start, hit.start + len(before) - 1) in names
                and not any(
                    _ends_in_next_row(other, end, starts) for end in ends[hit.start]
                )
            ):
                joined.add(at)
                break
    return [hit for at, hit in enumerate(hits) if at not in joined]


def _is_list(hits: list[_RawHit], start: int, end: int, raw: str) -> bool:
    """Tell whether the names in ``raw[start:end]`` are the items of a list.

    "China, Taiwan" and "Taiwan - China" are. "Congo, Democratic Republic of" is one
    name.
    """
    if _OF.search(raw, start, end) or not _ITEM_GAP.search(raw, start, end):
        return False
    first = bisect_left(hits, start, key=attrgetter("start"))
    last = bisect_left(hits, end, key=attrgetter("start"))
    names = [
        hit
        for hit in hits[first:last]
        if hit.end <= end and not hit.is_phrase and not hit.code_shaped
    ]
    stored = [hit for hit in names if not hit.folded]
    return any(
        _ITEM_GAP.search(raw, one.end, other.start)
        for items in (names, stored)
        for one, other in pairwise(leftmost_longest(items))
    )


def _ends_in_next_row(hit: _RawHit, end: int, starts: set[int]) -> bool:
    """Tell whether *hit* goes on after *end* with a name from the next row or cell.

    In the rows "Congo, Dem. Rep." and "Congo, Rep.", "Dem. Rep." and the second
    "Congo" are no name.
    """
    gap = _ROW_GAP.match(hit.surface, end - hit.start)
    return gap is not None and hit.start + gap.end() in starts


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
