"""Stored names by their words, to find them in another form or order in a text."""

import re
from array import array
from collections.abc import Iterator, Set
from functools import lru_cache
from itertools import islice
from typing import NamedTuple

from resolvekit._core.parse.readings import SHORTENED, TURNING_MARK, SourceText, Words
from resolvekit._core.util.name_forms import said_by, words_of
from resolvekit._core.util.name_words import ABBREVIATIONS, is_legal_form
from resolvekit._core.util.normalization import without_accents
from resolvekit._core.util.string_table import StringTable

_MOST_WORDS = 12
# "the" and "of" are no words of a name's key, but stand between them.
_MOST_PLACES = 2 * _MOST_WORDS
_CLOSED_BY = {"(": ")", "[": "]"}
# What can be added at the end of a form.
_CLOSING = frozenset({".", *_CLOSED_BY.values()})
# What ends a line or a cell.
_EDGE = re.compile(r"[ \xa0]*(?:\Z|[\n\r\t;|\"])")
# The "of" of a longer name: "Korea, Republic of Kenya".
_NAME_FOLLOWS = re.compile(r" (?:the )?[^\W\d_a-z]")
_ENDS_IN_OF = re.compile(r"\bof(?:\s+the)?$", re.IGNORECASE)
_LONG_WORD = re.compile(r"[^\W\d_]{4,}")


class Form(NamedTuple):
    """A place in a text that has the words of a stored name.

    Attributes:
        start: Where it starts.
        end: Where it ends.
        rows: The rows of the stored names.
        abbreviations: How many of the words are abbreviations that need a full stop.
    """

    start: int
    end: int
    rows: list[int]
    abbreviations: int


class WrittenForms:
    """The names of a table, found by the words that they have.

    A text has the words of a name in their order, or with the first ones at the end:
    "Korea (Republic of)" and "Congo, Democratic Republic of".

    Args:
        names: The names of the pack, as the profile normalizes them.
        count: How many of them, from the first one on, are stored names.
    """

    def __init__(self, names: StringTable, count: int) -> None:
        self._names = names
        self._count = count
        # The rows of the names that do not equal their key, and these keys. The others
        # are found in the names themselves, which are many in the large packs.
        self._rows = array("I")
        # The most words of a name whose key begins with two words, at the hash of
        # these. Other words can have the same place, so it can be too high.
        self._most_words = bytearray(4 << count.bit_length())

        def keys() -> Iterator[str]:
            for row, name in enumerate(islice(names, count)):
                if name.isalpha():
                    continue
                words = said_by(name)
                if 1 < len(words) <= _MOST_WORDS:
                    place = self._place(f"{words[0]} {words[1]}")
                    self._most_words[place] = max(self._most_words[place], len(words))
                    key = " ".join(words)
                    if key != name:
                        self._rows.append(row)
                        yield key

        self._keys = StringTable(keys())

    def _place(self, pair: str) -> int:
        return hash(pair) & len(self._most_words) - 1

    def find(self, source: SourceText, known: Set[tuple[int, int]]) -> Iterator[Form]:
        """Yield the forms in the plain reading of *source*, which can overlap.

        Args:
            source: The text.
            known: The original offsets of names that need not be found again. They are
                only left out where that saves work.
        """
        words = source.words
        most_words, mask = self._most_words, len(self._most_words) - 1
        for first, pair in words.pairs:
            if most := most_words[hash(pair) & mask]:
                yield from self._in_order(source, known, first, most)
        for first, mark in words.turns:
            yield from self._turned(words, first, mark)

    def _in_order(
        self, source: SourceText, known: Set[tuple[int, int]], first: int, most: int
    ) -> Iterator[Form]:
        """Yield the forms of up to *most* words that begin with the one at *first*."""
        words = source.words
        text = words.text
        said: list[str] = []
        start = words.starts[first]
        for at in range(first, min(first + _MOST_PLACES, len(words))):
            if at > first and not words.is_joined(at):
                return
            if not words.says[at]:
                continue
            said.append(words.says[at])
            if len(said) == 1:
                continue
            if len(said) > most:
                return
            rows = self._rows_of(said)
            if not rows:
                continue
            end = words.ends[at]
            names = self._names.at(rows)
            open_ended = {name for name in names if _ENDS_IN_OF.search(name)}
            if (
                not open_ended
                and text[end : end + 1] not in _CLOSING
                and source.plain.span(start, end) in known
            ):
                # Neither "of" nor a mark is added to it below.
                continue
            places = _places_of(text[start:end])
            fitting = {
                name
                for name in {*names}
                if _keeps_marks(text, start, end, name)
                and _keeps_of(places, name, all_of_them="\n" in text[start:end])
            }
            if not open_ended.isdisjoint(fitting):
                for last in range(at + 1, min(at + 3, len(words))):
                    if words.is_joined(last) and _ENDS_IN_OF.search(
                        text[start : words.ends[last]]
                    ):
                        end = words.ends[last]
            rows = [
                row for row, name in zip(rows, names, strict=True) if name in fitting
            ]
            yield from _form(text, start, end, rows)

    def _turned(self, words: Words, first: int, mark: str) -> Iterator[Form]:
        """Yield the forms whose name begins with the word at *first*, after *mark*.

        In running text a comma also stands between two names. So the words after it
        have to end in "of", or the form is a whole line or cell: "Sudan, South".
        """
        text = words.text
        opening: list[str] = []
        word_start = words.starts[first]
        for at in range(first, min(first + _MOST_PLACES, len(words))):
            if at > first and not words.is_joined(at):
                return
            if words.says[at]:
                opening.append(words.says[at])
                if len(opening) == 2 and not self._can_be_name(opening):
                    return
            end = words.ends[at]
            in_line = False
            if mark != ",":
                if text[end : end + 1] != _CLOSED_BY[mark]:
                    continue
                end += 1
            elif _ENDS_IN_OF.search(text[word_start:end]):
                if _NAME_FOLLOWS.match(text, end):
                    continue
            elif _EDGE.match(text, end) and "\n" not in text[word_start:end]:
                in_line = True
            else:
                continue
            if opening:
                yield from self._closed(words, first, end, opening, in_line)

    def _closed(
        self,
        words: Words,
        first: int,
        end: int,
        opening: list[str],
        in_line: bool,
    ) -> Iterator[Form]:
        """Yield the forms with *opening* after the rest of the name, which ends at *end*.

        With *in_line*, the form has to begin the line or cell.
        """
        text = words.text
        said = opening
        places = _places_of(text[words.starts[first] : end])
        for at in range(first - 1, max(-1, first - 1 - _MOST_PLACES), -1):
            start = words.starts[at]
            if words.says[at]:
                said = [*opening, words.says[at], *said[len(opening) :]]
                rows = self._rows_of(said)
                if rows and (not in_line or _begins_line(text, start)):
                    rest = text[start : words.ends[first - 1]]
                    used = places | {len(opening) + at for at in _places_of(rest)}
                    rows = [
                        row
                        for row in rows
                        if _keeps_of(
                            used,
                            self._names[row],
                            all_of_them="\n" in text[start:end],
                        )
                    ]
                    yield from _form(text, start, end, rows)
            if not words.is_joined(at) or len(said) == _MOST_WORDS:
                return

    def _can_be_name(self, said: list[str]) -> bool:
        """Whether a name can begin with the first two words and have as many."""
        most = self._most_words[self._place(f"{said[0]} {said[1]}")]
        return len(said) <= most

    def _rows_of(self, said: list[str]) -> list[int]:
        """Return the rows of the names with these words, which are at least two."""
        if not self._can_be_name(said):
            return []
        key = " ".join(said)
        rows = [self._rows[at] for at in self._keys.find(key)]
        same = [row for row in self._names.find(key) if row < self._count]
        if same and said_by(key) == said:
            rows = sorted(rows + same)
        return rows


def _keeps_marks(text: str, start: int, end: int, name: str) -> bool:
    """Whether the commas and brackets of *name* allow it for ``text[start:end]``.

    A comma that the name does not have stands between two names. One that the text does
    not have can do so too, if a single word follows it: "Samoa, American", as in "In
    Samoa American tourists". A whole line or cell is a name with or without it. Over
    two lines, a name has all its marks, because each line can be an item of its own.
    """
    on_one_line = "\n" not in text[start:end]
    if on_one_line and _begins_line(text, start) and _EDGE.match(text, end):
        return True
    marks = [mark.end() for mark in TURNING_MARK.finditer(name)]
    missing = len(marks) - len(TURNING_MARK.findall(text, start, end))
    if missing < 0 or name.count(",") < text.count(",", start, end):
        return False
    return not missing or (
        on_one_line
        and (
            len(name[marks[-1] :].split()) > 1
            or is_legal_form(name[marks[-1] :])
            or _missing_mark(text, start, end) == 1
        )
    )


def _keeps_of(places: Set[int], name: str, *, all_of_them: bool) -> bool:
    """Whether each "of" of a text, which stands at *places*, is one of *name*.

    A text may leave it out, but the "South of Sudan" is not South Sudan. With
    *all_of_them* it may not, because "Republic" can end a line before "Sudan".
    """
    stored = _places_of(name)
    return places == stored if all_of_them else places <= stored


@lru_cache(maxsize=1024)
def _places_of(name: str) -> frozenset[int]:
    """Return after how many words of *name* it has an "of"."""
    places = set()
    count = 0
    for word, says in zip(*words_of(name), strict=True):
        count += bool(says)
        if word[0].casefold() == "of":
            places.add(count)
    return frozenset(places)


def _form(text: str, start: int, end: int, rows: list[int]) -> Iterator[Form]:
    """Yield the form in ``text[start:end]``, if it can be a name with these rows."""
    if not rows:
        return
    end += _missing_mark(text, start, end)
    surface = text[start:end]
    if any(
        surface.count(one) != surface.count(other) for one, other in _CLOSED_BY.items()
    ):
        return
    if _has_capitals(surface):
        abbreviations = sum(
            without_accents(word[0]) in ABBREVIATIONS for word in words_of(surface)[0]
        )
        yield Form(start, end, rows, abbreviations)


def _missing_mark(text: str, start: int, end: int) -> int:
    """Return 1 if the character at *end* closes a bracket or an abbreviation."""
    mark = text[end : end + 1]
    if mark == ".":
        last = re.search(r"\w+$", text[start:end])
        return last is not None and last[0].casefold() in SHORTENED
    return any(
        mark == closing
        and text.count(opening, start, end) > text.count(mark, start, end)
        for opening, closing in _CLOSED_BY.items()
    )


def _begins_line(text: str, start: int) -> bool:
    """Whether only spaces are between *start* and the line or cell before it."""
    while start and text[start - 1] in " \xa0":
        start -= 1
    return not start or text[start - 1] in '\n\r\t;|"'


def _has_capitals(text: str) -> bool:
    """Whether the long words begin with a capital, or the text does if it has none."""
    words = _LONG_WORD.findall(text) or [text]
    return all(
        word[0].isupper() or word[0].upper() == word[0].lower() for word in words
    )


__all__ = ["Form", "WrittenForms"]
