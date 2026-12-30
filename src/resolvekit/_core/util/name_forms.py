"""Other ways to write one name, such as "Netherlands (the)" for "the Netherlands"."""

import re
from collections.abc import Iterator
from itertools import chain, product
from typing import Final

from resolvekit._core.util.name_words import in_other_numerals

# Characters that are not seen: control characters, marks of the direction of text, and
# the byte order mark that a CSV file can begin with.
_UNSEEN: Final = dict.fromkeys(
    code
    for code in (
        *(*range(0x20), 0x7F, 0xAD, 0x061C, 0x200B, 0x200E, 0x200F, 0xFEFF),
        *(*range(0x202A, 0x202F), *range(0x2060, 0x206A)),
    )
    if not chr(code).isspace()
)
# These shape letters in Persian and in Indian scripts, so they count within a text.
_JOINERS: Final = " \u200c\u200d"
# Full-width characters, as Chinese and Japanese keyboards give.
_NARROW: Final = {code: chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)}
_QUOTES: Final = (
    '"\uff02\u201c\u201d\u201e\u00ab\u00bb\u2039\u203a\u300c\u300d\u300e\u300f'
)
_STOPS: Final = ".,;:\u3001\u3002\uff0c\uff0e\uff1a\uff1b"
_QUOTED: Final = re.compile(rf"[{_QUOTES}]([^{_QUOTES}]+)[{_QUOTES}][{_STOPS}]*")
_SINGLE_QUOTED: Final = re.compile(rf"['\u2018\u201a](.*\S.*)['\u2019][{_STOPS}]*")
_END_STOP: Final = re.compile(rf"(?<=[^\s{_STOPS}])\s*[{_STOPS}]+$")

# "(1)", "[a]", "(1,2)" and "[1][2]", after a name in a published table.
_NOTE: Final = r"(?:\d{1,2}|[a-z])"
_NOTE_MARKS: Final = re.compile(
    rf"(?<=\S)(?:\s*[(\[]\s*{_NOTE}(?:\s*,\s*{_NOTE})*\s*[)\]])+[\s{_STOPS}]*$"
)

_ARTICLE: Final = re.compile(r"the\s+(?=\S)", re.IGNORECASE)
_ARTICLE_AT_END: Final = re.compile(
    r"(?<=\S)\s*(?:,\s*the|\(\s*the\s*\))$", re.IGNORECASE
)
# Without "the", a shorter text in small letters is an ordinary word: "the who".
_SHORTEST_UNCAPITALIZED: Final = 4

# "Korea (Republic of)" and "Korea, Republic of".
_INVERTED: Final = re.compile(
    r"(?P<name>[^,()]+?)\s*(?:,\s*(?P<after>[^,()]+)|\(\s*(?P<within>[^()]+?)\s*\))$"
)
_OPEN_END: Final = re.compile(r"\bof(?:\s+the)?$", re.IGNORECASE)

_SPACED_INITIALS: Final = re.compile(r"(?<=\b[^\W\d_]\.)\s(?=[^\W\d_]\.)")
_INITIALS: Final = re.compile(r"\b(?:[^\W\d_]\.){2,}")
_AND: Final = re.compile(r"\s+and\s+|\s*&\s*", re.IGNORECASE)

# What each abbreviation can stand for in the name of a place or organization.
_ABBREVIATIONS: Final = {
    "dem": ("democratic",),
    "e": ("east", "eastern"),
    "eq": ("equatorial",),
    "fed": ("federated", "federal"),
    "is": ("islands", "island"),
    "isl": ("islands", "island"),
    "n": ("north", "northern"),
    "rep": ("republic",),
    "s": ("south", "southern"),
    "w": ("west", "western"),
}
_ABBREVIATION: Final = re.compile(
    rf"\b({'|'.join(_ABBREVIATIONS)})\.(?=\s|$)", re.IGNORECASE
)
_MOST_ABBREVIATIONS: Final = 3


def unwrapped(text: str) -> str:
    """Return *text* without quotation marks around the whole and unseen characters."""
    shown = " ".join(text.translate(_UNSEEN).split()).strip(_JOINERS)
    quoted = _QUOTED.fullmatch(shown) or _SINGLE_QUOTED.fullmatch(shown)
    return quoted[1].strip() if quoted else shown


def plain_text(text: str) -> str:
    """Return *text* without what a file or keyboard put around it.

    That is what :func:`unwrapped` leaves out, and the width of full-width letters.
    """
    return unwrapped(text).translate(_NARROW)


def without_end_stop(text: str) -> str:
    """Return *text* without a full stop, comma, colon or semicolon at its end."""
    return _END_STOP.sub("", text)


def without_note_marks(text: str) -> str:
    """Return *text* without footnote marks in brackets at its end: "Kenya (1)"."""
    return _NOTE_MARKS.sub("", text)


def other_forms(text: str) -> Iterator[tuple[str, ...]]:
    """Yield *text* as the same name is written elsewhere, the closest form first.

    The forms differ in the article "the", in the order of a name such as "Korea
    (Republic of)", in "&" for "and", in a Roman numeral for a number, in the full stops
    of initials or at the end, and in common abbreviations with a full stop. Each item
    holds the readings of one form, which are several for an abbreviation such as "S.",
    south or southern. A form is only worth something when it is a stored name.
    """
    given = " ".join(text.split())
    seen = {given}
    texts = dict.fromkeys((given, without_end_stop(given)))
    for ordered in chain.from_iterable(map(_orders, texts)):
        closed = _SPACED_INITIALS.sub("", ordered)
        for words in (ordered, closed, _INITIALS.sub(_without_stops, closed)):
            for readings in ((words,), _written_out(words)):
                # The same text without its full stop comes later.
                ended = words == without_end_stop(words)
                numerals = map(in_other_numerals, readings if ended else ())
                for joined in (
                    readings,
                    tuple(_AND.sub(" and ", reading) for reading in readings),
                    tuple(_AND.sub(" & ", reading) for reading in readings),
                    *zip(*numerals, strict=True),
                ):
                    new = tuple(form for form in joined if form not in seen)
                    if new:
                        seen.update(new)
                        yield new


def _orders(text: str) -> Iterator[str]:
    yield text
    name = _ARTICLE_AT_END.sub("", text)
    if name != text:
        yield f"the {name}"
    inverted = _INVERTED.fullmatch(name)
    if inverted is not None:
        opening = inverted["after"] or inverted["within"]
        if _OPEN_END.search(opening):
            name = f"{opening} {inverted['name']}"
            yield name
    name = _ARTICLE.sub("", name, count=1) if _ARTICLE.match(name) else name
    if len(name) >= _SHORTEST_UNCAPITALIZED or name.isupper():
        yield name


def _without_stops(initials: re.Match[str]) -> str:
    return initials[0].replace(".", "")


def _written_out(text: str) -> tuple[str, ...]:
    """Return each reading of the abbreviations in *text*, or *text* without any."""
    parts = _ABBREVIATION.split(text)
    if not 1 < len(parts) <= 2 * _MOST_ABBREVIATIONS + 1 or not re.search(
        r"\w", "".join(parts[::2])
    ):
        return (text,)
    choices = [
        _ABBREVIATIONS[part.casefold()] if place % 2 else (part,)
        for place, part in enumerate(parts)
    ]
    return tuple("".join(reading) for reading in product(*choices))


__all__ = [
    "other_forms",
    "plain_text",
    "unwrapped",
    "without_end_stop",
    "without_note_marks",
]
