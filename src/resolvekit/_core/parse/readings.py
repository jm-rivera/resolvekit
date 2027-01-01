"""What ``parse()`` reads in a text besides its characters.

A name can hold characters that are not seen, letters of full width, joined letters,
accents that are characters of their own, hyphens for its spaces, or a word that a hyphen
breaks at the end of a line. ``SourceText`` has the readings of the text without them,
which keep the offsets of the original. It also has the places of abbreviations such as
"N." and "Rep.", which can belong to the name beside them. One text serves all packs.
"""

from __future__ import annotations

import re
import unicodedata
from array import array
from bisect import bisect_left
from functools import cached_property
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

from resolvekit._core.parse.offsets import compose_aligned
from resolvekit._core.util.name_forms import NARROW, UNSEEN, words_of
from resolvekit._core.util.name_words import ABBREVIATIONS, SHORT_FORMS
from resolvekit._core.util.normalization import (
    fold_for_match,
    straighten_punctuation,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

    from resolvekit._core.parse.automaton import _RawHit

# A point of the compass has its full stop, or is a capital before a word: "N Korea".
# The letter in "U.S. Korea" and "KENYA'S SUDAN" is none. "is." and "am." are mostly the
# verb, or the time of day.
_WORDS = "|".join(short for short in ABBREVIATIONS if short[:2] not in {"am", "is"})
_ABBREVIATION = re.compile(
    r"(?<!\b[A-Za-z]\.)(?<!\bU\.\s)(?<![^\W_]')(?<!\w)"
    rf"(?:(?P<word>(?ai:{_WORDS})|I(?ai:sl?)|(?!(?<=\d\s)AM\.)A(?ai:m(?:er)?))\."
    r"|(?P<point>[NSEW])(?=[^\S\n\t\r]+[^\W\d_]{2}))"
)
# The space after an abbreviation. It can break the line after a full stop.
_BLANK = re.compile(r"[^\S\n]*\n?[^\S\n]*")
# These tell one place from another with the same word in its name.
_TELLS_APART = re.compile(r"[NSEW]|E[Qq]")
# "E" is "and" in Italian and Portuguese: "BRASIL E CHINA".
_CAPITALS = re.compile(r"\s+[^\W\d_a-z]{2}")
# "D." at the start of a line, an entry or a cell.
_NUMBERING = re.compile(r"(?:^|[\n;|]|[-*\u2022] )[^\S\n]*([A-Z])\.(?=\s)")

# "Dem. Rep." tells North Korea from South Korea before and after the name.
_DEMOCRATIC = re.compile(
    r"\b(?ai:Dem\.\s(?:People's\s)?Rep\.)(?P<of>\s(?:of\s)?)?(?P<the>the\s)?"
)
_BEFORE_DEMOCRATIC = re.compile(r"\s?[,(]?\s?$")
_LINE_OR_CELL_END = re.compile(r"[^\S \xa0]")

# A proper name with hyphens. "long-term" cannot be one.
_HYPHENATED = re.compile(r"(?<![\w-])[^\W\d_a-z]\w*(?:-\w+)+")
# A hyphen in a word at the end of a line. Layout may have added it, and then leaves at
# least two letters on each side.
_LINE_BREAK = re.compile(
    r"(?<=[^\W\d_]{2})[-\u2010\u00ad][^\S\r\n]*(?:\r\n|\n|\r)[^\S\r\n]*"
    r"(?=[^\W\d_]{2})"
)
# How much text on each side of a hyphen can belong to the same name.
_REACH = 50
_AMPERSAND = re.compile(r"\s*&(?:amp;)?\s*")
_AND = " and "

# What can stand between two words of one name.
_GAP = re.compile(r"[-\u2010-\u2015/,.()\[\]*\s]*")
_AFTER_PLURAL = frozenset({"' ", "\u2019 "})
_BLANK_LINE = re.compile(r"\n\s*\n")
SHORTENED = frozenset({*ABBREVIATIONS, *SHORT_FORMS})
# What stands before the part of a name that is written first elsewhere.
TURNING_MARK = re.compile(r"[,(\[]")

# Joined Latin letters, and the shapes of Arabic and Hebrew letters within a word. PDF
# files give them for the letters.
_JOINED_LETTERS = "\ufb00-\ufdff\ufe70-\ufefc"
_JOINED_LETTER = re.compile(f"[{_JOINED_LETTERS}]")

# Full-width marks are left to ``SourceText.plain``, because Chinese text is full of
# them and names have none.
_SHAPED = re.compile(
    f"[{re.escape(''.join(map(chr, UNSEEN)))}\uff10-\uff19\uff21-\uff3a\uff41-\uff5a{_JOINED_LETTERS}]"
)

ARABIC = re.compile("[\u0600-\u06ff]")
# The form of each Arabic letter that fold_for_match() gives, and nothing for a mark. The
# ending "-an" stays, because it tells "a cup" (\u0643\u0648\u0628\u064b\u0627) from Cuba.
_FOLDED_ARABIC = {
    code: folded
    for code in range(0x0600, 0x0700)
    if code != ord("\N{ARABIC FATHATAN}")
    and (folded := fold_for_match(chr(code))) != chr(code)
}

# The sign of a doubled letter at the end of a word. It stays too: "insistent"
# (\u0645\u0635\u0631\u0651) is not Egypt.
_DOUBLED_END = re.compile("\u0651(?=[\u064b-\u0652]*(?![\u0600-\u06ff]))")


class Reading(NamedTuple):
    """A text with the original offsets of its characters.

    Attributes:
        text: The text to look for names in.
        starts: The offset at which each character starts, or -1 if it was put in.
        ends: The offset at which each character ends, or -1 if it was put in.
    """

    text: str
    starts: Sequence[int]
    ends: Sequence[int]

    @classmethod
    def of(cls, raw: str) -> Reading:
        return cls(raw, range(len(raw)), range(1, len(raw) + 1))

    def replaced(self, matches: Iterable[re.Match[str]], text: str) -> Reading:
        """Return the reading with *text* for each match."""
        parts: list[str] = []
        starts: list[int] = []
        ends: list[int] = []
        at = 0
        for match in matches:
            parts += self.text[at : match.start()], text
            starts += [*self.starts[at : match.start()], *[-1] * len(text)]
            ends += [*self.ends[at : match.start()], *[-1] * len(text)]
            at = match.end()
        parts.append(self.text[at:])
        return Reading(
            "".join(parts),
            [*starts, *self.starts[at:]],
            [*ends, *self.ends[at:]],
        )

    def without_unseen(self) -> Reading:
        """Return the reading as it looks, with one character for each letter.

        It has no unseen characters, full-width letters or joined letters, and an
        accent is in the character of its letter.
        """
        reading = self
        if _SHAPED.search(self.text):
            reading = self._translated(
                {
                    **UNSEEN,
                    **NARROW,
                    **{
                        ord(letter): unicodedata.normalize("NFKC", letter)
                        for letter in _JOINED_LETTER.findall(self.text)
                    },
                }
            )
        if unicodedata.is_normalized("NFC", reading.text):
            return reading
        text, starts, ends = compose_aligned(
            reading.text, [*reading.starts], [*reading.ends]
        )
        return Reading(text, starts, ends)

    def _translated(self, table: Mapping[int, str | None]) -> Reading:
        """Return the reading with the text that *table* has for each character."""
        written = [table.get(ord(char), char) or "" for char in self.text]
        kept = [at for at, text in enumerate(written) for _ in text]
        return Reading(
            "".join(written),
            [self.starts[at] for at in kept],
            [self.ends[at] for at in kept],
        )

    def with_folded_arabic(self) -> Reading:
        """Return the reading with one letter for those that Arabic writers mix up.

        A mark that is left out belongs to the letter before it.
        """
        if self.text.translate(_FOLDED_ARABIC) == self.text:
            return self
        doubled = {mark.start() for mark in _DOUBLED_END.finditer(self.text)}
        written: list[str] = []
        starts: list[int] = []
        ends: list[int] = []
        for at, char in enumerate(self.text):
            folded = char if at in doubled else _FOLDED_ARABIC.get(ord(char), char)
            if folded:
                written.append(folded)
                starts.append(self.starts[at])
                ends.append(self.ends[at])
            elif ends:
                ends[-1] = self.ends[at]
        return Reading("".join(written), starts, ends)

    def span(self, start: int, end: int) -> tuple[int, int] | None:
        """Return the original offsets of ``[start, end)``, if it has them."""
        first, last = self.starts[start], self.ends[end - 1]
        return None if first < 0 or last < 0 else (first, last)


class Words:
    """The words of a text, and which of them can belong to one name.

    Most texts have few words that a name has, so what only these need is found when it
    is asked for.

    Attributes:
        text: The text.
        starts: Where each word starts.
        ends: Where each word ends.
        says: What each word says. "the" and "of" say nothing.
        pairs: What each two words say that only "the" and "of" stand between, after
            the place of the first of them. A gap can keep them apart.
    """

    def __init__(self, text: str) -> None:
        self.text = text
        words, self.says = words_of(text)
        # A match takes much more memory, and a text can have many words.
        self.starts = array("I", map(re.Match.start, words))
        self.ends = array("I", map(re.Match.end, words))
        telling = [place for place, says in enumerate(self.says) if says]
        self.pairs = [
            (first, f"{self.says[first]} {self.says[second]}")
            for first, second in pairwise(telling)
        ]

    def __len__(self) -> int:
        return len(self.starts)

    def gap(self, place: int) -> str:
        """Return the text between the word at *place* and the one before it."""
        return self.text[self.ends[place - 1] : self.starts[place]]

    def is_joined(self, place: int) -> bool:
        """Whether the word at *place* can be of the same name as the one before it.

        A full stop ends the name, unless it is that of an abbreviation. Neither it nor
        a comma can end the line, because the next one can begin another row. A tab
        stands between two cells.
        """
        if not place:
            return False
        gap = self.gap(place)
        # "Peoples' Republic" has an apostrophe there.
        is_plural = gap in _AFTER_PLURAL and self.text[self.ends[place - 1] - 1] in "sS"
        if gap == " " or is_plural:
            return True
        if not _GAP.fullmatch(gap) or "\t" in gap or _BLANK_LINE.search(gap):
            return False
        if "\n" in gap and ("," in gap or "." in gap):
            return False
        if "." not in gap:
            return True
        last = self.text[self.starts[place - 1] : self.ends[place - 1]].casefold()
        return len(last) == 1 or last in SHORTENED

    @cached_property
    def turns(self) -> list[tuple[int, str]]:
        """The place of each word after a bracket or comma in a name, and that mark."""
        places = {
            bisect_left(self.starts, mark.end())
            for mark in TURNING_MARK.finditer(self.text)
        }
        return [
            (place, mark)
            for place in sorted(places)
            if 0 < place < len(self)
            and len(mark := self.gap(place).strip()) == 1
            and TURNING_MARK.match(mark)
            and self.is_joined(place)
        ]


class SourceText:
    """A text, and what every pack reads in it.

    Attributes:
        raw: The text as the caller gave it.
        straight: The text with ASCII apostrophes and dashes, at the same offsets.
    """

    def __init__(self, raw: str) -> None:
        self.raw = raw
        self.straight = straighten_punctuation(raw)

    def others(self) -> Iterator[Reading]:
        """Yield the other readings of the text, each made when it is asked for."""
        if self.with_and is not None:
            yield self.with_and
        if self.seen is not None:
            yield self.seen
        if self.folded_arabic is not None:
            yield self.folded_arabic
        yield from self.without_line_breaks
        yield from self.without_hyphens

    @cached_property
    def with_and(self) -> Reading | None:
        """The text with "and" for each "&", or None if it has none."""
        if "&" not in self.raw:
            return None
        whole = Reading.of(self.straight)
        return whole.replaced(_AMPERSAND.finditer(self.straight), _AND)

    @cached_property
    def seen(self) -> Reading | None:
        """The text as it looks, or None if its characters are as they look."""
        if self.straight.isascii() and self.straight.isprintable():
            return None
        whole = Reading.of(self.straight)
        seen = whole.without_unseen()
        return None if seen is whole else seen

    @cached_property
    def folded_arabic(self) -> Reading | None:
        """The text without the hamza of its alefs, if it has Arabic to fold."""
        if self.straight.isascii():
            return None
        whole = self.seen or Reading.of(self.straight)
        if not ARABIC.search(whole.text):
            return None
        folded = whole.with_folded_arabic()
        return None if folded.text == whole.text else folded

    @cached_property
    def _line_breaks(self) -> list[re.Match[str]]:
        return [*_LINE_BREAK.finditer(self.raw)]

    @cached_property
    def without_line_breaks(self) -> list[Reading]:
        """The text with its broken words put together, without and with the hyphen.

        "Niger-\\nia" is Nigeria, and "Guinea-\\nBissau" is Guinea-Bissau.
        """
        if not self._line_breaks:
            return []
        whole = Reading.of(self.straight)
        return [
            whole.replaced(self._line_breaks, hyphen).without_unseen()
            for hyphen in ("", "-")
        ]

    @cached_property
    def plain(self) -> Reading:
        """The text in which codes and abbreviations are looked for.

        It has ASCII apostrophes, but the dashes of the original: "DE\u2013FR" has two
        codes, and "DE-FR" may be one. Each line ends with "\\n" alone, after a space
        for the "\\r" of Windows.
        """
        plain = self._narrow
        if "\r" not in plain.text:
            return plain
        lines = plain.text.replace("\r\n", " \n").replace("\r", "\n")
        return plain._replace(text=lines)

    @cached_property
    def words(self) -> Words:
        """The words of ``plain``."""
        return Words(self.plain.text)

    @property
    def _narrow(self) -> Reading:
        """The text as it looks, with ASCII apostrophes and its own dashes."""
        if self.raw.isascii() and self.seen is None:
            return Reading.of(self.raw)
        whole = self.seen or Reading.of(self.straight)
        chars = (
            self.raw[place] if char == "-" else char
            for place, char in zip(whole.starts, whole.text, strict=True)
        )
        return whole._replace(text="".join(chars).translate(NARROW))

    @cached_property
    def without_hyphens(self) -> list[Reading]:
        """The text around proper names with hyphens, with spaces for these."""
        whole = self.seen or Reading.of(self.straight)
        if self._line_breaks:
            whole = self.without_line_breaks[-1]
        text = whole.text
        chars: list[str] | None = None
        groups: list[tuple[int, int]] = []
        for name in _HYPHENATED.finditer(text):
            chars = chars or [*text]
            for place in range(*name.span()):
                if chars[place] == "-":
                    chars[place] = " "
            start, end = _whole_words(text, *name.span())
            if groups and start <= groups[-1][1]:
                groups[-1] = groups[-1][0], max(end, groups[-1][1])
            else:
                groups.append((start, end))
        return [
            Reading(
                "".join((chars or ())[start:end]),
                whole.starts[start:end],
                whole.ends[start:end],
            )
            for start, end in groups
        ]

    @cached_property
    def _abbreviations(self) -> list[re.Match[str]]:
        return [*_ABBREVIATION.finditer(self.plain.text)]

    @cached_property
    def _abbreviation_starts(self) -> list[int]:
        starts = self.plain.starts
        return [starts[abbreviation.start()] for abbreviation in self._abbreviations]

    def count_abbreviations(self, start: int, end: int) -> int:
        """Return how many abbreviations start in ``[start, end)`` of the original."""
        found = self._abbreviation_starts
        return bisect_left(found, end) - bisect_left(found, start)

    @cached_property
    def _cut_starts(self) -> frozenset[int]:
        """The offsets at which a name lacks the point of the compass before it."""
        plain = self.plain
        numbering = [*_NUMBERING.finditer(plain.text)]
        numbered = {letter.start(1) for letter in numbering}
        letters = {letter[1] for letter in numbering}
        cut = set()
        for abbreviation in self._abbreviations:
            end = abbreviation.end()
            if point := abbreviation["point"]:
                if point == "E" and _CAPITALS.match(plain.text, end):
                    continue
            elif not _TELLS_APART.fullmatch(abbreviation["word"]) or (
                # "E." after "D." numbers an entry of a list.
                abbreviation.start() in numbered
                and chr(ord(abbreviation["word"][0]) - 1) in letters
            ):
                continue
            if (blank := _BLANK.match(plain.text, end)) and blank.end() < len(
                plain.text
            ):
                cut.add(plain.starts[blank.end()])
        return frozenset(cut)

    def without_cut_names(self, hits: list[_RawHit]) -> list[_RawHit]:
        """Drop the names of which the text around them makes another name.

        "N. Ireland" is not Ireland, and "Korea, Dem. Rep." is not South Korea, whether
        or not the whole is a stored name.
        """
        if self._cut_starts:
            hits = [hit for hit in hits if hit.start not in self._cut_starts]
        if not self._democratic:
            return hits
        known = {hit.start for hit in hits}
        starts, ends = set(), set()
        for start, before, after in self._democratic:
            starts |= after
            if start not in known and known.isdisjoint(after):
                ends.add(before)
        return [hit for hit in hits if hit.start not in starts and hit.end not in ends]

    @cached_property
    def _democratic(self) -> list[tuple[int, int, frozenset[int]]]:
        """Return the places beside each "Dem. Rep." where names can start or end.

        They are the start of "Dem. Rep. of", or -1 without "of", where a name can end
        before it, and where one can start after it. None starts in the next line or
        cell, which holds another name.
        """
        text, starts, ends = self.plain
        found = []
        for republic in _DEMOCRATIC.finditer(text):
            first = republic.start()
            before = _BEFORE_DEMOCRATIC.search(text, max(0, first - 3), first)
            last = (before.start() if before else first) - 1
            after = {republic.end(), republic.start("the")} if republic["of"] else set()
            joint = (republic["of"] or "") + (republic["the"] or "")
            if _LINE_OR_CELL_END.search(joint):
                after = set()
                if not (before and before[0].strip()):
                    last = -1
            found.append(
                (
                    starts[first] if "of" in joint else -1,
                    ends[last] if last >= 0 else -1,
                    frozenset(
                        starts[place] for place in after if 0 <= place < len(text)
                    ),
                )
            )
        return found


def _whole_words(text: str, first: int, last: int) -> tuple[int, int]:
    """Return the offsets of the words around ``[first, last)``."""
    start, end = max(0, first - _REACH), min(len(text), last + _REACH)
    if start:
        start = text.find(" ", start, first) + 1 or first
    if end < len(text):
        end = max(last, text.rfind(" ", last, end))
    return start, end


def without_unseen(text: str) -> str:
    """Return *text* without unseen characters and full-width letters."""
    return text.translate(UNSEEN).translate(NARROW)


__all__ = [
    "ARABIC",
    "SHORTENED",
    "TURNING_MARK",
    "Reading",
    "SourceText",
    "Words",
    "without_unseen",
]
