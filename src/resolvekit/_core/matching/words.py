"""Read a text or a stored name as words, and sort its words by what they add."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Iterator, Sequence
from functools import cache, lru_cache
from importlib.resources import files
from typing import Any, Final

from resolvekit._core.util.name_words import ROMAN_NUMERALS, number_in_digits
from resolvekit._core.util.normalization import (
    TYPED_PUNCTUATION,
    fold_for_match,
    without_accents,
)


@cache
def load_data(name: str) -> Any:
    """Return a JSON file of this package."""
    data = files("resolvekit._core.matching").joinpath("data", name)
    return json.loads(data.read_text(encoding="utf-8"))


_KNOWLEDGE: Final = load_data("knowledge.json")
_ONE_SPELLING: Final[dict[str, str]] = _KNOWLEDGE["one_spelling"]
_ABBREVIATIONS: Final[dict[str, str]] = _KNOWLEDGE["abbreviations"]
_POINTS: Final[dict[str, str]] = _KNOWLEDGE["points"]

FUNCTION_WORDS: Final = frozenset(_KNOWLEDGE["function_words"].split())

# The words that describe the kind of a name, such as "county" or "inc", by class.
LIGHT_WORDS: Final = {
    name: FUNCTION_WORDS | {_ONE_SPELLING.get(word, word) for word in listed.split()}
    for name, listed in _KNOWLEDGE["light_words"].items()
}
CLASSES: Final = tuple(LIGHT_WORDS)

# Legal forms that stand for each other, such as "Inc" and "Corp".
LEGAL_FAMILY: Final = {
    _ONE_SPELLING.get(word, word): family
    for family, listed in enumerate(_KNOWLEDGE["legal_families"])
    for word in listed.split()
}

# Words that say what a body is. Without one, as in "Climate change", the text is a topic.
KINDS: Final = frozenset(_KNOWLEDGE["kinds"].split())
# Words before what a name does not include.
LIMITS: Final = frozenset(_KNOWLEDGE["limits"].split())
_DIRECTIONS: Final = frozenset(_KNOWLEDGE["directions"].split())
# Words that tell two names apart, so none of them is a slip for another.
_FIXED_WORDS: Final = _DIRECTIONS | {*_KNOWLEDGE["fixed_words"].split()}

# Words that stand for longer or other ones, such as "st" and "islands".
COMMON_SPELLINGS: Final = frozenset(_ONE_SPELLING.values())
_HAN: Final = re.compile(r"[\u3400-\u9fff]")
# Brackets and commas of Chinese and Japanese, and dashes and apostrophes. One of these
# is a letter to Unicode (U+02BC), and stays in its word.
_STANDARD_MARKS: Final = str.maketrans("（）［］，：；", "()[],:;") | {  # noqa: RUF001 - full width
    code: mark for code, mark in TYPED_PUNCTUATION.items() if not chr(code).isalpha()
}
_LETTERS: Final = str.maketrans("łøđðþıæœºª", "loddtiaooa")
_WORD: Final = re.compile(r"[^\W_]+")
_INITIALS: Final = re.compile(
    r"\b[^\W\d_](?:\.[^\W\d_])+\b\.?|\b(?:[^\W\d_]\.\s?){2,}|\b(?:[A-Z] )+[A-Z]\b"
)
# The letters of "C&A" and "AT and T" are no words.
_JOINED_LETTERS: Final = re.compile(r"([A-Z]{1,2})(?: ?& ?| and )([A-Z])")
# "Eq. Guinea", "Cayman Is." and "Falkland Is (Malvinas)".
_SHORT: Final = re.compile(
    rf"\b(?i:({'|'.join(_ABBREVIATIONS)}))\.(?=\s|$|\W)|(?<=\w\s)I[sS](?=\s*(?:$|[(,]))"
)
_PHRASES: Final[dict[str, str]] = _KNOWLEDGE["phrases"]
_PHRASE: Final = re.compile(rf"\b(?:{'|'.join(_PHRASES)})\b")
_LABEL: Final = re.compile(r"(?<=\w\s)[^\W\d_](?![.'\u2019\w])")
_DECIMAL: Final = re.compile(r"(?<!\S)0?[.,](?=\d)")
_LAST_ZEROS: Final = re.compile(r"(?<=\d)p(\d*?)0+(?=\D|$)")
# "1,000,000", the list "1,2,3", and a point or the comma of "1,5".
_THOUSANDS: Final = re.compile(r"(?<![\d.,])[1-9]\d{0,2}(?:,\d{3})+(?!,?\d)")
_NUMBERS: Final = re.compile(r"(?<![\d.,])\d+(?:,\d{1,2}){2,}(?!,?\d)")
_DECIMAL_COMMA: Final = re.compile(r"(?<=\d),(?=\d{1,2}(?!\d))")
_POINT: Final = re.compile(rf"(?<=\d)\.(?=\d)|{_DECIMAL_COMMA.pattern}")
_BESIDE_DIGITS: Final = re.compile(r"(?<=\d) (?=\d)")
_COOPERATION: Final = re.compile(r"\bco[- ]operat")
_POSSESSIVE: Final = re.compile(r"(?<=\w\w)['’`]s\b")  # noqa: RUF001 - an apostrophe
BRACKET: Final = re.compile(r"\s*[(\[]([^)\]]+)[)\]]\s*")


def split_words(text: str) -> list[str]:
    """Return the words of *text* without case, accents or punctuation.

    "U.S." is one word, as is "0.5", and the spellings of a common word are one word,
    also "II" and "2". A text of symbols only is one word.
    """
    return list(_split(text))


@lru_cache(maxsize=16384)
def _split(text: str) -> tuple[str, ...]:
    joined = _THOUSANDS.sub(lambda m: m[0].replace(",", ""), text)
    joined = _NUMBERS.sub(lambda m: m[0].replace(",", " "), joined)
    joined = _DECIMAL.sub("0p", joined)
    joined = _POINT.sub("p", joined)
    joined = _LAST_ZEROS.sub(lambda m: f"p{m[1]}" if m[1] else "", joined)
    if letters := _JOINED_LETTERS.fullmatch(joined.strip()):
        joined = "".join(letters.groups())
    joined = _SHORT.sub(_written_out, joined)
    joined = _INITIALS.sub(lambda m: re.sub(r"[.\s]", "", m[0]) + " ", joined)
    folded = _POSSESSIVE.sub("s", fold_for_match(joined))
    folded = _COOPERATION.sub("cooperat", folded.translate(_LETTERS))
    folded = _PHRASE.sub(lambda m: _PHRASES[m[0]], folded)
    found = [_ONE_SPELLING.get(word, word) for word in _WORD.findall(folded)]
    if len(found) > 1 and len(found[1]) > 3:
        found[0] = _POINTS.get(found[0], found[0])
    for i in range(1, len(found)):
        if found[i] in ROMAN_NUMERALS and (len(found[i]) > 1 or i == len(found) - 1):
            found[i] = number_in_digits(found[i]) or found[i]
    found = [word.lstrip("0") or word if word.isdigit() else word for word in found]
    return tuple(found or folded.split())


def _written_out(short: re.Match[str]) -> str:
    return _ABBREVIATIONS.get((short[1] or "is").casefold(), short[0])


def spaced_numbers(text: str) -> str:
    """Return *text* with "1,2" as the two numbers of a list."""
    return _DECIMAL_COMMA.sub(", ", text)


def standard_form(text: str) -> str:
    """Return *text* with one form of each letter, space and mark that looks the same.

    Accents are composed, each run of spaces is one space, and the dashes, apostrophes
    and wide brackets are those of a keyboard. Two texts that differ only in these are
    written alike.
    """
    if not text.isascii():
        text = unicodedata.normalize("NFC", text).translate(_STANDARD_MARKS)
    return " ".join(text.split())


def has_han(word: str) -> bool:
    """Whether a word has Chinese characters, each of which is a word or a part."""
    return _HAN.search(word) is not None


def is_direction(word: str) -> bool:
    return word in _DIRECTIONS


def labels(text: str, *, in_capitals: bool) -> set[str]:
    """Return the single capitals that *text* uses as words, as in "Block A Tackle".

    Args:
        text: The text as written.
        in_capitals: Whether a letter of a text in capitals counts. It is "and" in
            "BOSNIA E HERZEGOVINA".
    """
    if text.isupper() and not in_capitals:
        return set()
    found = {m[0].casefold() for m in _LABEL.finditer(text) if m[0].isupper()}
    return found - (FUNCTION_WORDS - {"a", "d", "e", "i"})


def similar_spellings(word: str) -> Iterator[tuple[str, str]]:
    """Yield the long words that names have in one short spelling, with that one."""
    for long, short in _ONE_SPELLING.items():
        if len(long) > 3 and abs(len(long) - len(word)) < 2:
            yield long, short


def tells_apart(typed: str, meant: str) -> bool:
    """Whether two words say different things, so neither is a slip for the other."""
    if typed in _FIXED_WORDS and meant in _FIXED_WORDS:
        return True
    return any(char.isdigit() for char in typed + meant)


def content(words: Sequence[str], class_: str) -> list[str]:
    """Return the words that carry the name, or all of a name of light words."""
    return (
        [word for word in words if word not in LIGHT_WORDS[class_]]
        or [word for word in words if word not in FUNCTION_WORDS]
        or list(words)
    )


def beginning(words: Sequence[str], class_: str) -> list[str]:
    """Return the content of *words*, and the letter of a name such as "Block A"."""
    body, last = content(words, class_), words[-1]
    if len(last) == 1 and last in FUNCTION_WORDS and last not in body:
        return [*body, last]
    return body


def run_together(words: Sequence[str]) -> str:
    """Return *words* without the spaces, except that "1 2" is not "12"."""
    return _BESIDE_DIGITS.sub("\x1f", " ".join(words)).replace(" ", "")


def key_of(*parts: str) -> int:
    """Return the 64-bit key under which the index files *parts*."""
    digest = hashlib.blake2b("\x1f".join(parts).encode(), digest_size=8).digest()
    return int.from_bytes(digest, "little")


def is_initials_of(short: str, words: list[str]) -> bool:
    """Whether the letters of *short* begin words of *words*, in order.

    Small words count, as in "DFID", if at most one other word is without a letter. So
    "DAC" is not short for "Developing countries and territories, unallocated by
    country", where "and" would be its second letter.
    """
    telling = [word for word in words if word not in FUNCTION_WORDS]
    read = words if len(telling) <= len(short) + 1 else telling
    letters = iter(word[0] for word in read)
    return len(short) > 1 and all(letter in letters for letter in short)


def kilometres(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the distance between two points on the Earth."""
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    part = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 12742 * math.asin(min(1.0, math.sqrt(part)))


def accents(text: str) -> str:
    """Return the letters of *text* that have an accent, in one order."""
    if text.isascii():
        return ""
    return "".join(
        sorted(c for c in text.casefold() if c.isalpha() and without_accents(c) != c)
    )
