"""Stored names by their words, to find them in another form or order in a text."""

import re
from array import array
from collections.abc import Iterator, Set
from functools import lru_cache
from itertools import pairwise
from typing import NamedTuple

from resolvekit._core.parse.readings import Reading
from resolvekit._core.util.name_forms import words_of
from resolvekit._core.util.name_words import ABBREVIATIONS, SHORT_FORMS, is_legal_form
from resolvekit._core.util.normalization import without_accents
from resolvekit._core.util.string_table import StringTable

_MOST_WORDS = 12
# "the" and "of" are no words of a name's key, but stand between them.
_MOST_PLACES = 2 * _MOST_WORDS
# What can stand between two words of one name.
_GAP = re.compile(r"[-\u2010-\u2015/,.()\[\]*\s]*")
_BLANK_LINE = re.compile(r"\n\s*\n")
_CLOSED_BY = {"(": ")", "[": "]"}
# What stands before the part of a name that is written first elsewhere.
_MARK = re.compile(r"[,(\[]")
# What ends a line or a cell.
_EDGE = re.compile(r"[ \xa0]*(?:\Z|[\n\r\t;|\"])")
# The "of" of a longer name: "Korea, Republic of Kenya".
_NAME_FOLLOWS = re.compile(r" (?:the )?[^\W\d_a-z]")
_ENDS_IN_OF = re.compile(r"\bof(?:\s+the)?$", re.IGNORECASE)
_SHORTENED = frozenset({*ABBREVIATIONS, *SHORT_FORMS})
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


class _Word(NamedTuple):
    """A word of a text, and what it says. "the" and "of" say nothing."""

    start: int
    end: int
    says: str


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
        self._rows = array("I")
        begins: set[str] = set()

        def keys() -> Iterator[str]:
            for row in range(count):
                words = [said for _, _, said in words_of(names[row]) if said]
                if 1 < len(words) <= _MOST_WORDS:
                    self._rows.append(row)
                    begins.add(" ".join(words[:2]))
                    yield " ".join(words)

        self._keys = StringTable(keys())
        self._begins = StringTable(begins)

    def find(self, text: Reading) -> Iterator[Form]:
        """Yield the forms in *text*, which can overlap."""
        plain = text.text
        words = [_Word(*found) for found in words_of(plain)]
        # Whether a word goes on with the name of the word before it.
        joined = [False, *(_goes_on(plain, *pair) for pair in pairwise(words))]
        for first, word in enumerate(words):
            if word.says:
                yield from self._in_order(plain, words, joined, first)
            if first and joined[first]:
                gap = plain[words[first - 1].end : word.start].strip()
                if gap in _CLOSED_BY or gap == ",":
                    yield from self._turned(plain, words, joined, first, gap)

    def _in_order(
        self, text: str, words: list[_Word], joined: list[bool], first: int
    ) -> Iterator[Form]:
        """Yield the forms that begin with the word at *first*."""
        said: list[str] = []
        start = words[first].start
        for at in range(first, min(first + _MOST_PLACES, len(words))):
            if at > first and not joined[at]:
                return
            if not words[at].says:
                continue
            said.append(words[at].says)
            if len(said) == 1:
                continue
            if len(said) == 2 and " ".join(said) not in self._begins:
                return
            end = words[at].end
            rows = [
                row
                for row in self._rows_of(said)
                if _keeps_marks(text, start, end, self._names[row])
                and _keeps_of(
                    _places_of(text[start:end]),
                    self._names[row],
                    all_of_them="\n" in text[start:end],
                )
            ]
            if any(_ENDS_IN_OF.search(self._names[row]) for row in rows):
                for last in range(at + 1, min(at + 3, len(words))):
                    if joined[last] and _ENDS_IN_OF.search(
                        text[start : words[last].end]
                    ):
                        end = words[last].end
            yield from _form(text, start, end, rows)

    def _turned(
        self, text: str, words: list[_Word], joined: list[bool], first: int, mark: str
    ) -> Iterator[Form]:
        """Yield the forms whose name begins with the word at *first*, after *mark*.

        In running text a comma also stands between two names. So the words after it
        have to end in "of", or the form is a whole line or cell: "Sudan, South".
        """
        opening: list[str] = []
        word_start = words[first].start
        for at in range(first, min(first + _MOST_PLACES, len(words))):
            if at > first and not joined[at]:
                return
            if words[at].says:
                opening.append(words[at].says)
                if len(opening) == 2 and " ".join(opening) not in self._begins:
                    return
            end = words[at].end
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
                yield from self._closed(
                    text, words, joined, first, end, opening, in_line
                )

    def _closed(
        self,
        text: str,
        words: list[_Word],
        joined: list[bool],
        first: int,
        end: int,
        opening: list[str],
        in_line: bool,
    ) -> Iterator[Form]:
        """Yield the forms with *opening* after the rest of the name, which ends at *end*.

        With *in_line*, the form has to begin the line or cell.
        """
        said = opening
        places = _places_of(text[words[first].start : end])
        for at in range(first - 1, max(-1, first - 1 - _MOST_PLACES), -1):
            word = words[at]
            if word.says:
                said = [*opening, word.says, *said[len(opening) :]]
                rows = self._rows_of(said)
                if rows and (not in_line or _begins_line(text, word.start)):
                    rest = text[word.start : words[first - 1].end]
                    used = places | {len(opening) + at for at in _places_of(rest)}
                    rows = [
                        row
                        for row in rows
                        if _keeps_of(
                            used,
                            self._names[row],
                            all_of_them="\n" in text[word.start : end],
                        )
                    ]
                    yield from _form(text, word.start, end, rows)
            if not joined[at] or len(said) == _MOST_WORDS:
                return

    def _rows_of(self, said: list[str]) -> list[int]:
        """Return the rows of the names with these words."""
        return [self._rows[at] for at in self._keys.find(" ".join(said))]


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
    marks = [mark.end() for mark in _MARK.finditer(name)]
    missing = len(marks) - len(_MARK.findall(text, start, end))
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
    for start, end, says in words_of(name):
        count += bool(says)
        if name[start:end].casefold() == "of":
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
            without_accents(surface[at:to]) in ABBREVIATIONS
            for at, to, _ in words_of(surface)
        )
        yield Form(start, end, rows, abbreviations)


def _missing_mark(text: str, start: int, end: int) -> int:
    """Return 1 if the character at *end* closes a bracket or an abbreviation."""
    mark = text[end : end + 1]
    if mark == ".":
        last = re.search(r"\w+$", text[start:end])
        return last is not None and last[0].casefold() in _SHORTENED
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


def _goes_on(text: str, word: _Word, following: _Word) -> bool:
    """Whether *following* can be a word of the same name as *word* before it.

    A full stop ends the name, unless it is that of an abbreviation. Neither it nor a
    comma can end the line, because the next one can begin another row. A tab stands
    between two cells.
    """
    gap = text[word.end : following.start]
    if gap == " ":
        return True
    if not _GAP.fullmatch(gap) or "\t" in gap or _BLANK_LINE.search(gap):
        return False
    if "\n" in gap and ("," in gap or "." in gap):
        return False
    if "." not in gap:
        return True
    last = text[word.start : word.end].casefold()
    return len(last) == 1 or last in _SHORTENED


def _has_capitals(text: str) -> bool:
    """Whether the long words begin with a capital, or the text does if it has none."""
    words = _LONG_WORD.findall(text) or [text]
    return all(
        word[0].isupper() or word[0].upper() == word[0].lower() for word in words
    )


__all__ = ["Form", "WrittenForms"]
