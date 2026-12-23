"""A symspellpy index with the same results and faster lookups and builds.

symspellpy compares the query with one dictionary word at a time in Python. Here
rapidfuzz drops the words that are too far away in one C call, and symspellpy's own
selection rules then run over the few that are left.

This module imports symspellpy, so load it only when an index is built.
"""

import threading
from collections import defaultdict
from collections.abc import Callable, Iterable
from itertools import combinations
from pathlib import Path
from re import Pattern
from typing import IO, Any, override

from rapidfuzz import process
from rapidfuzz.distance import OSA
from symspellpy import SymSpell, Verbosity
from symspellpy.helpers import parse_words
from symspellpy.suggest_item import SuggestItem

# Entries kept per cache. A full cache is emptied.
_CACHE_MAX = 8192

# Lookups to answer by scanning the words before one of them builds the buckets.
# Together they cost about as much as the build.
_MAX_SCANS = 256

# The term, distance and count of a SuggestItem, which callers may change.
type _Match = tuple[str, int, int]

# The length of a delete, the delete, and the words that have it.
type _Bucket = tuple[int, str, list[str]]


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


class SymSpellIndex(SymSpell):
    """Drop-in ``SymSpell`` that always measures distance with rapidfuzz's OSA.

    Calls with options that resolvekit does not use go to symspellpy. Unlike there,
    ``lookup_compound`` does not record its corrections in ``replaced_words``.

    Most deletes come from one prefix only, and then list exactly the words with that
    prefix. Those deletes share one list, which makes the index smaller and faster to
    build. ``deletes`` has the same contents as in symspellpy, but only the methods
    here may change it.

    ``defer_buckets`` makes a new index usable as soon as its words are loaded. Until
    ``build_buckets`` has run, a lookup compares the query with every word of a
    similar length, which gives the same results.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._has_shared_buckets = False
        # True while the words have yet to go into _deletes. Lookups leave it alone.
        self._deferred = False
        self._scans = 0
        # The words of each length by position, for scans.
        self._words_by_length: dict[int, dict[int, str]] | None = None
        self._build_lock = threading.RLock()
        self.forget_prefixes()
        self._forget_results()

    def defer_buckets(self) -> None:
        """Only record the words added from now on, until ``build_buckets``."""
        if self._words or self._count_threshold != 1:
            raise ValueError("Only an empty index with the default threshold can defer")
        self._deferred = True

    def build_buckets(
        self, pace: Callable[[Iterable[str]], Iterable[str]] = iter
    ) -> None:
        """Index the words recorded since ``defer_buckets``, if any.

        Lookups on other threads go on meanwhile. *pace* may pause between words.
        """
        if not self._deferred:
            return
        with self._build_lock:
            if not self._deferred:
                return
            # An earlier build may have stopped partway.
            self._deletes = defaultdict(list)
            self._has_shared_buckets = False
            self.forget_prefixes()
            for word in pace(self._words):
                self._index_word(word)
            self.forget_prefixes()
            self._deferred = False
            self._words_by_length = None

    def reset_after_fork(self) -> None:
        """Free the lock if another thread was building when the process forked."""
        self._build_lock = threading.RLock()

    def _forget_results(self) -> None:
        """Start new caches, after every change to the index.

        A lookup keeps the cache it started with, so one that overlaps the change
        cannot store an outdated result in the new cache.
        """
        self._words_by_length = None
        self._matches: dict[tuple[str, int, int], tuple[_Match, ...]] = {}
        self._corrections: dict[tuple[str, int], _Match] = {}

    def forget_prefixes(self) -> None:
        """Free what is needed only to add entries, once the dictionaries are loaded.

        Entries can still be added later, after copying the shared lists.
        """
        # The distinct buckets of each prefix.
        self._prefix_buckets: dict[str, list[list[str]]] = {}
        # The same values, by the id of the bucket that the prefix shares.
        self._sharers: dict[int, list[list[str]]] = {}

    def _unshare_buckets(self) -> None:
        """Give every delete its own list, as symspellpy's own methods expect."""
        if self._has_shared_buckets:
            copies = {delete: [*bucket] for delete, bucket in self._deletes.items()}
            self._deletes = defaultdict(list, copies)
            self._has_shared_buckets = False
        self.forget_prefixes()

    @override
    def create_dictionary_entry(self, key: str, count: int) -> bool:
        if key in self._words or count <= 0 or self._count_threshold != 1:
            if self._count_threshold != 1:
                self._unshare_buckets()
            created = super().create_dictionary_entry(key, count)
            self._forget_results()
            return created

        if not self._deferred and self._has_shared_buckets and not self._prefix_buckets:
            self._unshare_buckets()
        self._words[key] = count
        self._max_length = max(self._max_length, len(key))
        if not self._deferred:
            self._index_word(key)
        self._forget_results()
        return True

    def _index_word(self, key: str) -> None:
        """Add *key* to the bucket of each of its deletes."""
        prefix = key[: self._prefix_length]
        buckets = self._prefix_buckets.get(prefix)
        if buckets is None:
            self._add_prefix(prefix, key)
        else:
            for bucket in buckets:
                bucket.append(key)

    def _add_prefix(self, prefix: str, key: str) -> None:
        """Index *key*, the first word seen with *prefix*."""
        deletes = self._deletes
        sharers = self._sharers
        shared = [key]
        buckets = [shared]
        self._prefix_buckets[prefix] = buckets
        sharers[id(shared)] = buckets
        self._has_shared_buckets = True
        # symspellpy indexes single deletes even when the maximum distance is 0.
        for delete in _deletes_of(prefix, max(self._max_dictionary_edit_distance, 1)):
            bucket = deletes.get(delete)
            if bucket is None:
                deletes[delete] = shared
                continue
            owner_buckets = sharers.get(id(bucket))
            if owner_buckets is None:
                bucket.append(key)
            else:
                # Another prefix shares this list, so this delete now needs its own.
                bucket = [*bucket, key]
                deletes[delete] = bucket
                owner_buckets.append(bucket)
            buckets.append(bucket)

    @override
    def delete_dictionary_entry(self, key: str) -> bool:
        self.build_buckets()
        self._unshare_buckets()
        deleted = super().delete_dictionary_entry(key)
        self._forget_results()
        return deleted

    @override
    def _load_bigram_dictionary_stream(
        self,
        corpus_stream: IO[str],
        term_index: int,
        count_index: int,
        separator: str | None = None,
    ) -> bool:
        try:
            return super()._load_bigram_dictionary_stream(
                corpus_stream, term_index, count_index, separator
            )
        finally:
            self._forget_results()

    @override
    def save_pickle(
        self,
        filename: Path | None = None,
        compressed: bool = True,
        to_bytes: bool = False,
    ) -> bytes | None:
        self.build_buckets()
        return super().save_pickle(filename, compressed, to_bytes)

    @override
    def load_pickle(
        self, data: bytes | Path, compressed: bool = True, from_bytes: bool = False
    ) -> bool:
        self.build_buckets()
        try:
            return super().load_pickle(data, compressed, from_bytes)
        finally:
            self.forget_prefixes()
            self._has_shared_buckets = True
            self._forget_results()

    @override
    def lookup(
        self,
        phrase: str,
        verbosity: Verbosity,
        max_edit_distance: int | None = None,
        include_unknown: bool = False,
        ignore_token: Pattern[str] | None = None,
        transfer_casing: bool = False,
    ) -> list[SuggestItem]:
        limit = self._max_dictionary_edit_distance
        if max_edit_distance is None:
            max_edit_distance = limit
        if (
            include_unknown
            or ignore_token is not None
            or transfer_casing
            or not 0 <= max_edit_distance <= limit
        ):
            self.build_buckets()
            return super().lookup(
                phrase,
                verbosity,
                max_edit_distance,
                include_unknown,
                ignore_token,
                transfer_casing,
            )
        return [
            SuggestItem(*match)
            for match in self._lookup(phrase, verbosity, max_edit_distance)
        ]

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
        phrase_len = len(phrase)
        if phrase_len - max_distance > self._max_length:
            return []
        find_all = verbosity == Verbosity.ALL
        only_top = verbosity == Verbosity.TOP
        words = self._words
        matches: list[_Match] = []
        if phrase in words:
            matches.append((phrase, 0, words[phrase]))
            if not find_all:
                return matches
        if max_distance == 0:
            return matches

        prefix_length = self._prefix_length
        prefix = phrase[:prefix_length]
        prefix_len = len(prefix)
        deletes = _deletes_of(prefix, max_distance)
        if self._deferred and self._may_scan():
            near, buckets = self._scan(phrase, deletes, max_distance)
        else:
            near, buckets = self._read_buckets(phrase, deletes, max_distance)
        near.discard(phrase)

        # From here on this is symspellpy's loop, over the near words only. The words
        # left out would change nothing there: each is past max_distance. A word
        # leaves *near* where symspellpy marks it as considered.
        best = max_distance  # Falls to the closest distance found, except for ALL.
        for delete_len, delete, bucket in buckets:
            if not near or prefix_len - delete_len > best:
                break
            suffix_matters = prefix_length - max_distance == delete_len
            for word in filter(near.__contains__, bucket):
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
                if delete_len == 0:
                    distance = max(phrase_len, word_len)
                elif word_len == 1:
                    distance = phrase_len - 1
                elif suffix_matters and _suffixes_differ(
                    phrase, word, min(phrase_len, word_len) - prefix_length
                ):
                    continue
                else:
                    near.remove(word)
                    distance = OSA.distance(phrase, word, score_cutoff=best)
                if distance > best:
                    continue
                match = (word, distance, words[word])
                if only_top and matches:
                    if distance < best or match[2] > matches[0][2]:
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

    def _may_scan(self) -> bool:
        """Count a scan. After many, build the buckets unless a thread already is."""
        self._scans += 1
        if self._scans > _MAX_SCANS and self._build_lock.acquire(blocking=False):
            try:
                self.build_buckets()
            finally:
                self._build_lock.release()
        return self._deferred

    def _read_buckets(
        self, phrase: str, deletes: Iterable[str], max_distance: int
    ) -> tuple[set[str], list[_Bucket]]:
        """Return the words near *phrase* and the buckets that may have them."""
        # Read with get(): _deletes is a defaultdict, which [] would add to.
        find_bucket = self._deletes.get
        buckets = [
            (len(delete), delete, bucket)
            for delete in deletes
            if (bucket := find_bucket(delete))
        ]
        near = {
            word
            for word, _, _ in process.extract(
                phrase,
                set().union(*[bucket for _, _, bucket in buckets]),
                scorer=OSA.distance,
                score_cutoff=max_distance,
                limit=None,
            )
        }
        return near, buckets

    def _scan(
        self, phrase: str, deletes: Iterable[str], max_distance: int
    ) -> tuple[set[str], list[_Bucket]]:
        """Return what ``_read_buckets`` does, with only the near words in buckets."""
        by_length = self._words_by_length
        if by_length is None:
            by_length = {}
            for position, word in enumerate(list(self._words)):
                by_length.setdefault(len(word), {})[position] = word
            self._words_by_length = by_length
        found: list[tuple[int, str]] = []
        for length in range(len(phrase) - max_distance, len(phrase) + max_distance + 1):
            if words := by_length.get(length):
                found += [
                    (position, words[position])
                    for _, _, position in process.extract(
                        phrase,
                        words,
                        scorer=OSA.distance,
                        score_cutoff=max_distance,
                        limit=None,
                    )
                ]
        # Buckets list their words in the order in which these were added.
        near = [word for _, word in sorted(found)]
        depth = max(self._max_dictionary_edit_distance, 1)
        near_deletes = [
            (word, _deletes_of(word[: self._prefix_length], depth)) for word in near
        ]
        buckets = [
            (len(delete), delete, bucket)
            for delete in deletes
            if (bucket := [word for word, of in near_deletes if delete in of])
        ]
        return set(near), buckets

    @override
    def lookup_compound(
        self,
        phrase: str,
        max_edit_distance: int,
        ignore_non_words: bool = False,
        transfer_casing: bool = False,
        split_by_space: bool = False,
        ignore_term_with_digits: bool = False,
    ) -> list[SuggestItem]:
        if (
            ignore_non_words
            or transfer_casing
            or split_by_space
            or ignore_term_with_digits
            or not 0 <= max_edit_distance <= self._max_dictionary_edit_distance
        ):
            self.build_buckets()
            return super().lookup_compound(
                phrase,
                max_edit_distance,
                ignore_non_words,
                transfer_casing,
                split_by_space,
                ignore_term_with_digits,
            )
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
        count: float = self.N
        for _, _, part_count in parts:
            count *= part_count / self.N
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
            distance == apart and count > corrected[2] / self.N * single[2]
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

    def _best_split(
        self, word: str, single: _Match | None, max_distance: int
    ) -> _Match | None:
        """Return the best of *single* and the corrections of *word* as two words."""
        best = single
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
            count = self._split_count(word, term, left, right, single)
            if best is None or distance < best[1] or count > best[2]:
                best = (term, distance, count)
        return best

    def _split_count(
        self, word: str, term: str, left: _Match, right: _Match, single: _Match | None
    ) -> int:
        count = self._bigrams.get(term)
        if count is None:
            return min(self.bigram_count_min, int(left[2] / self.N * right[2]))
        # A known pair beats the correction to a single word.
        if left[0] + right[0] == word:
            rival = max(left[2], right[2]) if single is None else single[2]
            return max(count, rival + 2)
        if single is not None and single[0] in (left[0], right[0]):
            return max(count, single[2] + 1)
        return count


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
