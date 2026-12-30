"""Other ways to write one name, such as "Netherlands (the)" for "the Netherlands"."""

import re
from collections.abc import Iterator
from itertools import product
from typing import Final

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


def other_forms(text: str) -> Iterator[tuple[str, ...]]:
    """Yield *text* as the same name is written elsewhere, the closest form first.

    The forms differ in the article "the", in the order of a name such as "Korea
    (Republic of)", in "&" for "and", in the full stops of initials, and in common
    abbreviations with a full stop. Each item holds the readings of one form, which
    are several for an abbreviation such as "S.", south or southern. A form is only
    worth something when it is a stored name.
    """
    given = " ".join(text.split())
    seen = {given}
    for ordered in _orders(given):
        closed = _SPACED_INITIALS.sub("", ordered)
        for words in (ordered, closed, _INITIALS.sub(_without_stops, closed)):
            for readings in ((words,), _written_out(words)):
                for joined in (
                    readings,
                    tuple(_AND.sub(" and ", reading) for reading in readings),
                    tuple(_AND.sub(" & ", reading) for reading in readings),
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


__all__ = ["other_forms"]
