"""A spelling index with symspellpy's results that is quick to load and small.

symspellpy finds the words near a query in a table of deletes, which takes long to
build and much memory for a large dictionary. Here the words of each length are
compared with the query all at once, one bit per word, and symspellpy's own selection
rules then run over the few that are near.

This module imports symspellpy, so load it only when an index is built.
"""

import struct
import sys
from array import array
from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator, Mapping
from functools import cache, cached_property, partial
from itertools import chain, combinations, compress
from operator import or_

from rapidfuzz import process
from rapidfuzz.distance import OSA
from symspellpy import SymSpell, Verbosity
from symspellpy.helpers import parse_words
from symspellpy.suggest_item import SuggestItem

from resolvekit._core.datapack import ArtifactFile

# Entries kept per cache. A full cache is emptied.
_CACHE_MAX = 8192

# An index of at most this many words compares all of them in one go. A larger one
# takes the words of each length by themselves, which leaves fewer to look at.
_SMALL_INDEX_WORDS = 15_000

# Only this many characters at the start of the query are compared bit by bit. More
# would rule out few further words.
_COMPARED_CHARS = 10

# Characters are compared by a code of this many bits, their code point's lowest. The
# letters a to z have different codes.
_CODE_BITS = 5
_LOWEST_BITS = bytes(byte % (1 << _CODE_BITS) for byte in range(256))

# Fills short words up in a small index. Few characters share its code.
_PADDING = "\x1f"

# What symspellpy divides word counts by to estimate probabilities.
_CORPUS_SIZE = SymSpell.N

# The term, distance and count of a SuggestItem, which callers may change.
type _Match = tuple[str, int, int]

_LENGTH_HEADER = struct.Struct("=III")  # Word length, words, bytes of UTF-8 text.
_COUNT_BYTES = array("q").itemsize
_POSITION_BYTES = array("I").itemsize


def _deletes_of(prefix: str, depth: int) -> dict[str, None]:
    """Return *prefix* and its deletes of up to *depth* characters, as ordered keys.

    The order is the one in which symspellpy's lookup derives them. Ties between
    suggestions depend on it.
    """
    deletes = [prefix]
    for size in range(len(prefix) - 1, max(len(prefix) - depth, 0) - 1, -1):
        shorter = list(map("".join, combinations(prefix, size)))
        shorter.reverse()
        deletes += shorter
    return dict.fromkeys(deletes)


@cache
def _alignments(max_distance: int, longer: int) -> list[tuple[int, int, int]]:
    """Return the ways a word *longer* than the query by that much can be near it.

    Each is ``(first, last, missing)``. All but *missing* of the query's characters
    are in the word, moved by *first* to *last* places. Every inserted or deleted
    character moves the ones after it by one place.
    """
    first, last = min(longer, 0), max(longer, 0)
    missing = max_distance - last
    ways = [(first, last, missing)]
    # The remaining edits may be substitutions, which move nothing, or
    # transpositions and pairs of an insertion and a deletion. One of these moves
    # characters by one more place, and leaves one character fewer missing.
    if spare := max_distance - abs(longer):
        extra = (spare + 1) // 2
        ways.append((first - extra, last + extra, missing - 1))
    return ways


@cache
def _bit_table(code: int, bit: int) -> bytes:
    """Return the table that translates *code* to a set *bit* and the rest to 0."""
    return bytes(1 << bit if byte == code else 0 for byte in range(256))


def _codes(text: str) -> bytes:
    """Return one code per character. Different characters may share a code."""
    if text.isascii():
        lowest = text.encode("ascii")
    else:
        lowest = text.encode("utf-32-le", "surrogatepass")[::4]
    return lowest.translate(_LOWEST_BITS)


# A word's place in the order in which the index was given them, the word, its count.
type _Row = tuple[int, str, int]

# A distance, words that may be within it, and a function from the index of one of
# them to its row.
type _Candidates = tuple[int, list[str], Callable[[int], _Row]]


def _get_all(
    table: dict[int, int], keys: list[int], places: int, make: Callable[[int], int]
) -> list[int]:
    """Return the sets in *table* for *keys* moved by *places*. Make missing ones."""
    move = places << _CODE_BITS
    try:
        return [table[key + move] for key in keys]
    except KeyError:
        return [
            table[key + move] if key + move in table else make(key + move)
            for key in keys
        ]


class _BitSets:
    """Compares many words with a query at once. Bit *i* of each set is word *i*."""

    def __init__(self, texts: tuple[str, ...], width: int, number: int) -> None:
        # The words, each of *width* characters, one after another.
        self._texts = texts
        self._width = width
        self._chunks = range((number + 63) // 64)
        # The codes at each place that a query has used, apart for every eighth word.
        self._columns: dict[int, list[bytes]] = {}
        # The words that have a code at a place, by ``place << _CODE_BITS | code``,
        # and the words that have it there or at the next place. Queries of two edits
        # look at 12 places, so the sets for 32 codes take at most 52 bytes a word in
        # each table. For the 712,000 words of the large geo packs they take 55 MB
        # together. Wider unions would take several times that, so only a small index
        # keeps them.
        self._sets: dict[int, int] = {}
        self._pairs: dict[int, int] = {}

    def having(self, keys: list[int], first: int, last: int) -> Iterable[int]:
        """Yield the words that have each character *first* to *last* places away.

        *keys* has the key in ``_sets`` of each character. Other characters may have
        the same code.
        """
        if first == last:
            return _get_all(self._sets, keys, first, self._make)
        having: Iterable[int] = _get_all(self._pairs, keys, last - 1, self._make_pair)
        for places in range(first, last - 1, 2):
            pairs = _get_all(self._pairs, keys, places, self._make_pair)
            having = map(or_, having, pairs)
        return having

    def _make(self, key: int) -> int:
        """Return the words that have the code of *key* at its place, and keep them."""
        place, code = divmod(key, 1 << _CODE_BITS)
        words = 0
        if 0 <= place < self._width:
            columns = self._columns.get(place)
            if columns is None:
                codes = b"".join(
                    [_codes(text[place :: self._width]) for text in self._texts]
                )
                columns = self._columns[place] = [codes[bit::8] for bit in range(8)]
            # Every eighth word gives one bit of each byte.
            for bit, column in enumerate(columns):
                bits = column.translate(_bit_table(code, bit))
                words |= int.from_bytes(bits, "little")
        self._sets[key] = words
        return words

    def _make_pair(self, key: int) -> int:
        """Return the words that have the code at its place or the next. Keep them."""
        here, following = _get_all(
            self._sets, [key, key + (1 << _CODE_BITS)], 0, self._make
        )
        # Without a copy where one of them is empty.
        words = here | following if here and following else here or following
        self._pairs[key] = words
        return words

    def numbers(self, words: int) -> list[int]:
        """Return the numbers of the bits that are set in *words*."""
        numbers = []
        if words.bit_count() < 32:
            while words:
                lowest = words & -words
                numbers.append(lowest.bit_length() - 1)
                words ^= lowest
            return numbers
        chunks = array("Q", words.to_bytes(8 * len(self._chunks), "little"))
        if sys.byteorder == "big":
            chunks.byteswap()
        for i in compress(self._chunks, chunks):
            chunk = chunks[i]
            before = 64 * i - 1
            while chunk:
                lowest = chunk & -chunk
                numbers.append(before + lowest.bit_length())
                chunk ^= lowest
        return numbers


def _lacking(having: Iterable[int], limit: int, among: int) -> list[int]:
    """Return the words that lack at most 0, 1 ... *limit* of the query's characters.

    *having* gives the words with each character. Only the words in *among* count.
    """
    if limit > 2:
        # resolvekit allows two edits. For more, leave it all to rapidfuzz.
        return [among] * (limit + 1)
    none = one = two = among
    if limit == 0:
        for have in having:
            none &= have
            if not none:
                break
        return [none]
    if limit == 1:
        for have in having:
            one = one & have | none
            none &= have
            if not one:
                break
        return [none, one]
    for have in having:
        two = two & have | one
        one = one & have | none
        none &= have
        if not two:
            break
    return [none, one, two]


def _is_wide(word: str) -> bool:
    """Tell whether Python takes more than one byte for each character of *word*."""
    return max(word, default="") > "\xff"


class _Words:
    """The words of one length, sorted, with the wide ones after the others.

    One wide character doubles the size of the string that it is in, so the wide words
    have a string of their own.
    """

    def __init__(
        self, length: int, text: bytes, counts: memoryview, positions: memoryview
    ) -> None:
        self._length = length
        self.counts = counts
        # The place of each word in the order in which the index was given them.
        self.positions = positions
        self.everything = (1 << len(counts)) - 1
        self._utf8: bytes | None = text
        self._narrow = self._wide = ""
        self._first_wide = 0

    def _decode(self) -> None:
        if (utf8 := self._utf8) is not None:
            text, length = utf8.decode("utf-8", "surrogatepass"), self._length
            first_wide = bisect_left(
                range(len(self)),
                True,
                key=lambda i: _is_wide(text[i * length : (i + 1) * length]),
            )
            self._narrow = text[: first_wide * length]
            self._wide = text[first_wide * length :]
            self._first_wide = first_wide
            self._utf8 = None  # Last, because other threads check it first.

    def utf8(self) -> bytes:
        """Return the text of all words."""
        utf8 = self._utf8
        if utf8 is not None:
            return utf8
        return (self._narrow + self._wide).encode("utf-8", "surrogatepass")

    @cached_property
    def bit_sets(self) -> _BitSets:
        self._decode()
        return _BitSets((self._narrow, self._wide), self._length, len(self))

    def at(self, numbers: list[int]) -> list[str]:
        """Return the words with these numbers. Decode the text first."""
        length, first_wide = self._length, self._first_wide
        # The numbers rise, so those of the wide words are at the end.
        split = bisect_left(numbers, first_wide)
        text = self._narrow
        words = [text[i * length : (i + 1) * length] for i in numbers[:split]]
        text, start = self._wide, first_wide * length
        for i in numbers[split:]:
            words.append(text[i * length - start : (i + 1) * length - start])
        return words

    def __getitem__(self, i: int) -> str:
        text = self._narrow
        if i >= self._first_wide:
            text, i = self._wide, i - self._first_wide
        return text[i * self._length : (i + 1) * self._length]

    def __len__(self) -> int:
        return len(self.counts)

    def __iter__(self) -> Iterator[str]:
        self._decode()
        return (self[i] for i in range(len(self)))

    def find(self, word: str) -> int | None:
        """Return the number of *word*, which has the right length."""
        self._decode()
        first, end = 0, self._first_wide
        if _is_wide(word):
            first, end = end, len(self)
        i = bisect_left(self, word, first, end)
        return i if i < end and self[i] == word else None


def _in_order(by_length: Mapping[int, _Words]) -> dict[str, int]:
    """Return all words and their counts in the order in which they were given."""
    ordered = sorted(
        row
        for words in by_length.values()
        for row in zip(words.positions, words, words.counts, strict=True)
    )
    return {word: count for _, word, count in ordered}


def _row_at(places: list[tuple[_Words, int]], candidate: int) -> _Row:
    words, i = places[candidate]
    return words.positions[i], words[i], words.counts[i]


def _query_keys(phrase: str) -> list[int]:
    """Return the start of *phrase* as keys for ``_BitSets.having``."""
    codes = _codes(phrase[:_COMPARED_CHARS])
    return [place << _CODE_BITS | code for place, code in enumerate(codes)]


class _SmallMatcher:
    """Compares all words at once, whatever their length."""

    def __init__(self, words: Mapping[str, int], max_distance: int) -> None:
        self._max_distance = max_distance
        # The order of *words* breaks ties.
        self._counts = dict(words)
        self._rows: list[_Row] = [
            (i, word, count) for i, (word, count) in enumerate(words.items())
        ]
        self._rows.sort(key=lambda row: len(row[1]))
        self._words = [word for _, word, _ in self._rows]
        lengths = list(map(len, self._words))
        # The number of words shorter than each length.
        self._shorter = [
            bisect_left(lengths, length)
            for length in range(max(lengths, default=0) + 2)
        ]
        width = _COMPARED_CHARS + max_distance
        text = "".join([word[:width].ljust(width, _PADDING) for word in self._words])
        self._bit_sets = _BitSets((text,), width, len(self._words))
        # The words that have a character at a possible place, by its key.
        self._having: dict[int, int] = {}

    def __len__(self) -> int:
        return len(self._words)

    def __iter__(self) -> Iterator[str]:
        return iter(self._words)

    def words(self) -> dict[str, int]:
        return dict(self._counts)

    def to_bytes(self) -> bytes:
        return _to_bytes(self._counts)

    def count(self, word: str) -> int | None:
        return self._counts.get(word)

    def candidates(
        self, phrase: str, max_distance: int, *, only_closest: bool
    ) -> Iterator[_Candidates]:
        """See ``_LargeMatcher.candidates``."""
        last = len(self._shorter) - 1
        start = self._shorter[min(max(len(phrase) - max_distance, 0), last)]
        # Where the words end that are longer than the query by 0, 1 ... characters.
        ends = [
            self._shorter[min(len(phrase) + longer + 1, last)]
            for longer in range(max_distance + 1)
        ]
        keys = _query_keys(phrase)
        try:
            having = [self._having[key] for key in keys]
        except KeyError:
            reach = self._max_distance
            having = list(self._bit_sets.having(keys, -reach, reach))
            self._having.update(zip(keys, having, strict=True))
        lacking = _lacking(
            having,
            max_distance,
            (1 << ends[-1]) - (1 << start),
        )
        found = 0
        # Each character more takes one edit, and only the others drop or replace one
        # of the query's characters.
        for longer, end in enumerate(ends):
            found |= lacking[max_distance - longer] & ((1 << end) - 1)
        numbers = self._bit_sets.numbers(found)
        yield (
            max_distance,
            [self._words[i] for i in numbers],
            lambda i: self._rows[numbers[i]],
        )


class _LargeMatcher:
    """Compares the words of one length at a time, which leaves fewer candidates."""

    def __init__(self, by_length: Mapping[int, _Words]) -> None:
        self._by_length = by_length

    def __len__(self) -> int:
        return sum(map(len, self._by_length.values()))

    def __iter__(self) -> Iterator[str]:
        return chain.from_iterable(self._by_length.values())

    def words(self) -> dict[str, int]:
        return _in_order(self._by_length)

    def to_bytes(self) -> bytes:
        return _join_columns(
            [
                (length, words.counts, words.positions, words.utf8())
                for length, words in self._by_length.items()
            ]
        )

    def count(self, word: str) -> int | None:
        words = self._by_length.get(len(word))
        if words is None or (i := words.find(word)) is None:
            return None
        return words.counts[i]

    def candidates(
        self, phrase: str, max_distance: int, *, only_closest: bool
    ) -> Iterator[_Candidates]:
        """Yield all words that may be within some distance, and few others.

        A caller that wants *only_closest* can stop at the first distance with a match.
        """
        keys = _query_keys(phrase)
        # The results of ``_lacking``, which the second distance uses again.
        compared: dict[tuple[int, int, int], list[int]] = {}
        # Most typos are a single edit.
        for distance in (
            (1, 2) if only_closest and max_distance == 2 else (max_distance,)
        ):
            spare = max_distance - distance
            texts: list[str] = []
            places: list[tuple[_Words, int]] = []
            for longer in range(-distance, distance + 1):
                words = self._by_length.get(len(phrase) + longer)
                if words is None:
                    continue
                found = 0
                for first, last, missing in _alignments(distance, longer):
                    lacking = compared.get((longer, first, last))
                    if lacking is None:
                        lacking = _lacking(
                            words.bit_sets.having(keys, first, last),
                            missing + spare,
                            words.everything,
                        )
                        compared[longer, first, last] = lacking
                    found |= lacking[missing]
                if found:
                    numbers = words.bit_sets.numbers(found)
                    texts += words.at(numbers)
                    places += [(words, i) for i in numbers]
            yield distance, texts, partial(_row_at, places)


class SymSpellIndex:
    """Gives the results of ``SymSpell.lookup`` and ``lookup_compound``.

    It has only the parts and options of ``SymSpell`` that resolvekit uses. The
    distance is always rapidfuzz's OSA, which equals symspellpy's default.
    """

    def __init__(
        self, max_dictionary_edit_distance: int = 2, prefix_length: int = 7
    ) -> None:
        if not 0 <= max_dictionary_edit_distance < prefix_length:
            raise ValueError("The prefix must be longer than the edit distance")
        self._max_distance = max_dictionary_edit_distance
        self._prefix_length = prefix_length
        self.load({})

    def load(self, words: Mapping[str, int]) -> None:
        """Replace all words. The order of *words* breaks ties, as in symspellpy."""
        if len(words) > _SMALL_INDEX_WORDS:
            self.load_bytes(_to_bytes(words))
        else:
            self._replace(_SmallMatcher(words, self._max_distance))

    def to_bytes(self) -> bytes:
        """Return the words in the form that ``load_bytes`` takes."""
        return self._matcher.to_bytes()

    def load_bytes(self, payload: bytes) -> None:
        """Replace all words with those in *payload*, from ``to_bytes``.

        Raises ``ValueError`` or ``struct.error`` if its size is wrong.
        """
        view = memoryview(payload)
        [lengths] = struct.unpack_from("=I", view)
        headers = [
            _LENGTH_HEADER.unpack_from(view, 4 + i * _LENGTH_HEADER.size)
            for i in range(lengths)
        ]
        rows = sum(number for _, number, _ in headers)
        start = 4 + lengths * _LENGTH_HEADER.size
        end = start + rows * (_COUNT_BYTES + _POSITION_BYTES)
        # A copy, so that the index does not keep the whole payload.
        columns = memoryview(payload[start:end])
        counts = columns[: rows * _COUNT_BYTES].cast("q")
        positions = columns[rows * _COUNT_BYTES :].cast("I")
        by_length = {}
        row = 0
        for length, number, size in headers:
            start, end = end, end + size
            next_row = row + number
            by_length[length] = _Words(
                length,
                bytes(view[start:end]),
                counts[row:next_row],
                positions[row:next_row],
            )
            row = next_row
        if end != len(payload) or len(positions) != rows:
            raise ValueError("The size of the payload does not match its header")

        if rows > _SMALL_INDEX_WORDS:
            self._replace(_LargeMatcher(by_length))
        else:
            self._replace(_SmallMatcher(_in_order(by_length), self._max_distance))

    def _replace(self, matcher: _SmallMatcher | _LargeMatcher) -> None:
        # Set by the owner to the dictionary files with exactly these words. Cleared
        # before the words change.
        self.source_files: list[ArtifactFile | None] | None = None
        # A lookup reads this once, and so sees either all old or all new words.
        self._matcher = matcher
        # A lookup keeps the cache it started with. These are replaced last, so one
        # that overlaps the change cannot store an outdated result in a new cache.
        self._matches: dict[tuple[str, int, int], tuple[_Match, ...]] = {}
        self._corrections: dict[tuple[str, int], _Match] = {}

    @property
    def word_count(self) -> int:
        return len(self._matcher)

    @property
    def words(self) -> dict[str, int]:
        """A new dictionary of all words and their counts, in their original order."""
        return self._matcher.words()

    def iter_words(self) -> Iterator[str]:
        return iter(self._matcher)

    def empty_copy(self) -> "SymSpellIndex":
        """Return an index with the same parameters and no words."""
        return SymSpellIndex(self._max_distance, self._prefix_length)

    def has_near(self, phrase: str, max_distance: int) -> bool:
        """Tell whether a word is within *max_distance* of *phrase*."""
        return bool(self._lookup(phrase, Verbosity.CLOSEST, max_distance))

    def lookup(
        self, phrase: str, verbosity: Verbosity, max_edit_distance: int | None = None
    ) -> list[SuggestItem]:
        if max_edit_distance is None:
            max_edit_distance = self._max_distance
        self._check_distance(max_edit_distance)
        return [
            SuggestItem(*match)
            for match in self._lookup(phrase, verbosity, max_edit_distance)
        ]

    def _check_distance(self, max_distance: int) -> None:
        if not 0 <= max_distance <= self._max_distance:
            raise ValueError("distance too large")

    def _lookup(
        self, phrase: str, verbosity: Verbosity, max_distance: int
    ) -> tuple[_Match, ...]:
        cache = self._matches
        key = (phrase, verbosity.value, max_distance)
        matches = cache.get(key)
        if matches is None:
            matches = tuple(self._find(phrase, verbosity, max_distance))
            if len(cache) >= _CACHE_MAX:
                cache.clear()
            cache[key] = matches
        return matches

    def _find(
        self, phrase: str, verbosity: Verbosity, max_distance: int
    ) -> list[_Match]:
        """Do what symspellpy's ``lookup`` does with default options."""
        matcher = self._matcher
        find_all = verbosity == Verbosity.ALL
        count = matcher.count(phrase)
        exact = [(phrase, 0, count)] if count is not None else []
        if max_distance == 0 or (exact and not find_all):
            return exact
        # Farther words change nothing then: symspellpy drops them once it meets one of
        # the closest. With more than two edits they could change the order of these.
        only_closest = not find_all and max_distance <= 2

        near: list[tuple[int, _Row]] = []
        for distance, words, row in matcher.candidates(
            phrase, max_distance, only_closest=only_closest
        ):
            near = [
                (edits, row(i))
                for _, edits, i in process.extract(
                    phrase,
                    words,
                    scorer=OSA.distance,
                    score_cutoff=distance,
                    limit=None,
                )
            ]
            if near:
                break
        if not only_closest:
            return self._select(phrase, near, verbosity, max_distance, exact)
        closest = min([edits for edits, _ in near], default=0)
        ranked = [
            (-count, word) for edits, (_, word, count) in near if edits == closest
        ]
        ranked.sort()
        if (
            verbosity == Verbosity.TOP
            and len(ranked) > 1
            and ranked[0][0] != ranked[1][0]
        ):
            del ranked[1:]
        if len({count for count, _ in ranked}) == len(ranked):
            return [(word, closest, -count) for count, word in ranked]
        # The order in which symspellpy meets words decides between equal counts.
        near = [match for match in near if match[0] == closest]
        return self._select(phrase, near, verbosity, max_distance, [])

    def _select(
        self,
        phrase: str,
        found: list[tuple[int, _Row]],
        verbosity: Verbosity,
        max_distance: int,
        matches: list[_Match],
    ) -> list[_Match]:
        """Run the loop of symspellpy's ``lookup`` over only the words *found* near.

        The words left out would change nothing there. A word leaves ``near`` where
        symspellpy marks it as considered.
        """
        # symspellpy keeps the words of each delete in the order they were added.
        found.sort(key=lambda match: match[1][0])
        near = {word: (edits, count) for edits, (_, word, count) in found}
        near.pop(phrase, None)
        find_all = verbosity == Verbosity.ALL
        only_top = verbosity == Verbosity.TOP
        phrase_len = len(phrase)
        prefix_length = self._prefix_length
        prefix = phrase[:prefix_length]
        prefix_len = len(prefix)
        buckets: dict[str, list[str]] = {}
        for word in near:
            for delete in _deletes_of(word[:prefix_length], self._max_distance):
                buckets.setdefault(delete, []).append(word)

        best = max_distance  # Falls to the closest distance found, except for ALL.
        for delete in _deletes_of(prefix, max_distance):
            delete_len = len(delete)
            if not near or prefix_len - delete_len > best:
                break
            suffix_matters = prefix_length - max_distance == delete_len
            for word in buckets.get(delete, ()):
                if word not in near:
                    continue
                word_len = len(word)
                if (
                    abs(word_len - phrase_len) > best
                    or word_len < delete_len
                    or (word_len == delete_len and word != delete)
                ):
                    continue
                word_prefix_len = min(word_len, prefix_length)
                if word_prefix_len > prefix_len and word_prefix_len - delete_len > best:
                    continue
                distance, count = near[word]
                if delete_len == 0:
                    distance = max(phrase_len, word_len)
                elif word_len == 1:
                    distance = phrase_len - 1
                elif suffix_matters and _suffixes_differ(
                    phrase, word, min(phrase_len, word_len) - prefix_length
                ):
                    continue
                else:
                    del near[word]
                if distance > best:
                    continue
                match = (word, distance, count)
                if only_top and matches:
                    if distance < best or count > matches[0][2]:
                        best = distance
                        matches[0] = match
                    continue
                if not find_all:
                    if distance < best:
                        matches = []
                    best = distance
                matches.append(match)
        if len(matches) > 1:
            matches.sort(key=lambda match: (match[1], -match[2]))
        return matches

    def lookup_compound(self, phrase: str, max_edit_distance: int) -> list[SuggestItem]:
        self._check_distance(max_edit_distance)
        words = parse_words(phrase)
        parts: list[_Match] = []
        previous_joined = False
        for i, word in enumerate(words):
            if (
                i > 0
                and not previous_joined
                and (
                    joined := self._join(
                        words[i - 1], word, parts[-1], max_edit_distance
                    )
                )
            ):
                parts[-1] = joined
                previous_joined = True
                continue
            previous_joined = False
            parts.append(self._correct_word(word, max_edit_distance))

        corrected = " ".join([term for term, _, _ in parts]).rstrip()
        # The product of the word probabilities, multiplied in symspellpy's order.
        count: float = _CORPUS_SIZE
        for _, _, part_count in parts:
            count *= part_count / _CORPUS_SIZE
        return [SuggestItem(corrected, OSA.distance(phrase, corrected), int(count))]

    def _top(self, word: str, max_distance: int) -> _Match | None:
        matches = self._lookup(word, Verbosity.TOP, max_distance)
        return matches[0] if matches else None

    def _join(
        self, previous: str, word: str, corrected: _Match, max_distance: int
    ) -> _Match | None:
        """Correct two words as one, if that is likelier than *corrected* and *word*."""
        joined = self._top(previous + word, max_distance)
        if joined is None:
            return None
        single = self._top(word, max_distance) or _unknown(word, max_distance)
        term, distance, count = joined
        distance += 1
        apart = corrected[1] + single[1]
        if distance < apart or (
            distance == apart and count > corrected[2] / _CORPUS_SIZE * single[2]
        ):
            return term, distance, count
        return None

    def _correct_word(self, word: str, max_distance: int) -> _Match:
        """Return the best correction of *word*, which may split it in two."""
        cache = self._corrections
        key = (word, max_distance)
        correction = cache.get(key)
        if correction is None:
            single = self._top(word, max_distance)
            if single is not None and (single[1] == 0 or len(word) == 1):
                correction = single
            else:
                correction = self._best_split(word, single, max_distance) or _unknown(
                    word, max_distance
                )
            if len(cache) >= _CACHE_MAX:
                cache.clear()
            cache[key] = correction
        return correction

    def _may_split(self, word: str, max_distance: int) -> bool:
        """Tell whether two words of the index may be near *word*, which has no space.

        One edit puts the space in, before a character or in place of it. A second one
        can change the left or the right part, but the other is then as it is in
        *word*.
        """
        if max_distance > 2:
            return True
        count = self._matcher.count
        places = range(1, len(word))
        if max_distance == 2:
            return any(
                count(word[:i]) is not None or count(word[i:]) is not None
                for i in places
            )
        return any(
            count(word[:i]) is not None
            and (count(word[i:]) is not None or count(word[i + 1 :]) is not None)
            for i in places
        )

    def _best_split(
        self, word: str, single: _Match | None, max_distance: int
    ) -> _Match | None:
        """Return the best of *single* and the corrections of *word* as two words."""
        best = single
        # Without a single word, the parts count however far they are from *word*.
        if single is not None and not self._may_split(word, single[1]):
            return single
        for i in range(1, len(word)):
            left = self._top(word[:i], max_distance)
            if left is None:
                continue
            right = self._top(word[i:], max_distance)
            if right is None:
                continue
            term = f"{left[0]} {right[0]}"
            # Past the cutoff rapidfuzz returns cutoff + 1, as symspellpy does here.
            distance = OSA.distance(word, term, score_cutoff=max_distance)
            if best is not None and distance > best[1]:
                continue
            count = min(
                SymSpell.bigram_count_min, int(left[2] / _CORPUS_SIZE * right[2])
            )
            if best is None or distance < best[1] or count > best[2]:
                best = (term, distance, count)
        return best


def _to_bytes(words: Mapping[str, int]) -> bytes:
    """Lay out *words* by length and then sorted, as ``_Words`` reads them."""
    by_length: dict[int, tuple[list[str], list[int]]] = {}
    for position, word in enumerate(words):
        group = by_length.get(len(word))
        if group is None:
            group = by_length[len(word)] = ([], [])
        group[0].append(word)
        group[1].append(position)
    columns = []
    for length, (group_words, group_positions) in by_length.items():
        order = sorted(
            range(len(group_words)),
            key=lambda i: (_is_wide(group_words[i]), group_words[i]),
        )
        ordered = [group_words[i] for i in order]
        columns.append(
            (
                length,
                memoryview(array("q", map(words.__getitem__, ordered))),
                memoryview(array("I", [group_positions[i] for i in order])),
                "".join(ordered).encode("utf-8", "surrogatepass"),
            )
        )
    return _join_columns(columns)


def _join_columns(columns: list[tuple[int, memoryview, memoryview, bytes]]) -> bytes:
    """Join the word length, counts, positions and text of each length."""
    headers = [
        _LENGTH_HEADER.pack(length, len(counts), len(text))
        for length, counts, _, text in columns
    ]
    return b"".join(
        [
            struct.pack("=I", len(columns)),
            *headers,
            *[counts for _, counts, _, _ in columns],
            *[positions for _, _, positions, _ in columns],
            *[text for *_, text in columns],
        ]
    )


def _unknown(word: str, max_distance: int) -> _Match:
    item = SuggestItem.create_with_probability(word, max_distance + 1)
    return item.term, item.distance, item.count


def _suffixes_differ(phrase: str, word: str, length: int) -> bool:
    """Tell whether symspellpy rejects *word* by the *length* letters past the prefix.

    It does when all allowed edits are in the prefix and what follows is different.
    """
    if length > 1 and phrase[1 - length :] != word[1 - length :]:
        return True
    return (
        length > 0
        and phrase[-length] != word[-length]
        and (
            phrase[-length - 1] != word[-length] or phrase[-length] != word[-length - 1]
        )
    )
