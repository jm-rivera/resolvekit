"""Other ways to write one name, such as "Netherlands (the)" for "the Netherlands"."""

import re
from collections.abc import Iterator
from itertools import chain, product
from typing import Final

# Characters of full-width text, as Chinese and Japanese keyboards give, and characters
# that are not seen, such as the byte order mark that a CSV file can begin with.
_PLAIN: Final = str.maketrans(
    {code: chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)}
    | {"\u3000": " "}
    | dict.fromkeys("\u00ad\u200b\u200e\u200f\u2060\ufeff")
)
_QUOTES: Final = '"\u201c\u201d\u201e\u00ab\u00bb\u2039\u203a\u300c\u300d\u300e\u300f'
_QUOTED: Final = re.compile(rf"[{_QUOTES}]([^{_QUOTES}]+)[{_QUOTES}]")
_SINGLE_QUOTED: Final = re.compile(r"['\u2018\u201a](.*\S.*)['\u2019]")
_END_STOP: Final = re.compile(r"(?<=\w)\s*[.,;:]+$")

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

_ROMAN: Final = tuple(
    tens + ones
    for tens in ("", "x", "xx", "xxx")
    for ones in ("", "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix")
)
# A number after a word, as in "Phase 2" and "Phase II".
_NUMBER_WORD: Final = re.compile(
    rf"(?<=\w )(?:[1-9]\d?|{'|'.join(sorted(filter(None, _ROMAN), key=len, reverse=True))})(?![\w.,])",
    re.IGNORECASE,
)


def plain_text(text: str) -> str:
    """Return *text* without what a file or keyboard put around it.

    That is quotation marks around the whole, full-width letters and characters that
    are not seen.
    """
    plain = " ".join(text.translate(_PLAIN).split())
    quoted = _QUOTED.fullmatch(plain) or _SINGLE_QUOTED.fullmatch(plain)
    return quoted[1].strip() if quoted else plain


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
    texts = dict.fromkeys((given, _END_STOP.sub("", given)))
    for ordered in chain.from_iterable(map(_orders, texts)):
        closed = _SPACED_INITIALS.sub("", ordered)
        for words in (ordered, closed, _INITIALS.sub(_without_stops, closed)):
            for readings in ((words,), _written_out(words)):
                for joined in (
                    readings,
                    tuple(_AND.sub(" and ", reading) for reading in readings),
                    tuple(_AND.sub(" & ", reading) for reading in readings),
                    tuple(
                        _NUMBER_WORD.sub(_other_numeral, reading)
                        for reading in readings
                    ),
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


def _other_numeral(number: re.Match[str]) -> str:
    text = number[0]
    if not text.isdecimal():
        return str(_ROMAN.index(text.lower()))
    return _ROMAN[int(text)].upper() if int(text) < len(_ROMAN) else text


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


__all__ = ["other_forms", "plain_text"]
