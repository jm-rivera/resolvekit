"""Deny-list gate for the parse() hot path.

The curated ``deny_list.json`` has these lists:

- ``terms``, words that never link unless they are in capitals: function words in
  several languages, such as "the", "de" and "et", and common nouns that equal a
  place alias in another language. "island" matches "Island", the Danish, German
  and Norwegian name of Iceland.
- ``owners``, for a term that is also a common personal name or word of users' own
  data, the bundled entities that it does not link to. A record of other data with the
  name "Mann" links.
- ``other_languages``, for such a noun, common words of the languages in which it is a
  name. It links with a capital, or in a script without capitals, when one of them is
  near and no word of ``english`` is. An empty word in ``before`` stands for the start
  of a sentence.
- ``other_capitals``, for a code or acronym that stands for something else too, words
  that are near it then. French "CAN" is a football cup, and "CAF" the African football
  confederation. Near one of them it does not link to its ``owners``, unless it is in a
  list of codes. ``in_brackets`` says if that holds in brackets too, where "(CAN)" is
  Canada.
- ``capitals``, English words that are also codes or names in capitals, such as
  "AND" (Andorra). They and the ``terms`` do not link among other words in capitals.
- ``phrases``, which hold a name without meaning it, such as "New Jersey". A phrase in
  Latin letters can have hyphens for its spaces.

``is_denied`` ignores case. ``gate_span`` runs it before the code-case gate and
lets all-capital text through. See the ``note`` field of ``deny_list.json``
before adding a term.
"""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import re
from collections.abc import Collection
from typing import NamedTuple

from resolvekit._core.util.name_forms import QUOTES


def _read_denylist() -> bytes:
    return (
        importlib.resources.files("resolvekit")
        .joinpath("_data/parse/deny_list.json")
        .read_bytes()
    )


class _OtherLanguages(NamedTuple):
    """Words that show that a term is a name, directly before it or anywhere near."""

    before: frozenset[str]
    near: frozenset[str]


class _OtherCapitals(NamedTuple):
    """The words near a code that stands for something else."""

    near: frozenset[str]
    owners: frozenset[str]
    in_brackets: bool


class _DenyList(NamedTuple):
    terms: frozenset[str]
    owners: dict[str, frozenset[str]]
    other_languages: dict[str, _OtherLanguages]
    english: frozenset[str]
    capitals: frozenset[str]
    other_capitals: dict[str, _OtherCapitals]
    phrases: tuple[str, ...]
    digest: str


def _load_deny_list() -> _DenyList:
    payload = _read_denylist()
    lists = json.loads(payload)
    return _DenyList(
        terms=frozenset(term.casefold() for term in lists["terms"]),
        owners={term: frozenset(ids) for term, ids in lists["owners"].items()},
        other_languages={
            term: _OtherLanguages(frozenset(words["before"]), frozenset(words["near"]))
            for term, words in lists["other_languages"].items()
        },
        english=frozenset(lists["english"]),
        capitals=frozenset(word.upper() for word in lists["terms"] + lists["capitals"]),
        other_capitals={
            code: _OtherCapitals(
                frozenset(one["near"]), frozenset(one["owners"]), one["in_brackets"]
            )
            for code, one in lists["other_capitals"].items()
        },
        phrases=tuple(lists["phrases"]),
        digest=hashlib.sha256(payload).hexdigest(),
    )


_DENY_LIST = _load_deny_list()

# With hyphens too, as in "Port-of-Spain".
PHRASES = tuple(
    dict.fromkeys(
        spelling
        for phrase in _DENY_LIST.phrases
        for spelling in (phrase, phrase.replace(" ", "-"))
    )
)

# The words beside a word, on the same line, quoted or not. "A" and "I" are too
# short to show whether a text is in capitals, so the word behind them counts.
_BLANK = r"[^\S\t\n\v\f\r\x85\u2028\u2029]+"
_APOSTROPHES = "'\u2019`\u00b4"
_MARKS = rf"[{QUOTES}\u2018]*"
_GAP = rf"{_MARKS}{_BLANK}{_MARKS}"
_WORD = rf"([\w{_APOSTROPHES}]+)"
_WORD_AFTER = re.compile(rf"{_GAP}(?:[AI]{_GAP})?{_WORD}")
_WORD_BEFORE = re.compile(rf"{_WORD}{_GAP}(?:[AI]{_GAP})?$")
# How far back to look for the start of the word before.
_WORD_BEFORE_REACH = 40

# How far around a word to look for the language of the text.
_LANGUAGE_REACH = 80
_LETTERS = re.compile(r"[^\W\d_]+")
_ARABIC_CONJUNCTIONS = ("\u0648", "\u0641")
_LINE_END = re.compile(r"[\n\r]")
_HYPHENS = frozenset("-\u2010\u2011")
# Codes of three letters with only a comma, a semicolon or a slash between them.
_CODE_LIST = re.compile(r"\b[A-Z]{3}(?:\s*[,;/|]\s*[A-Z]{3})+\b")


def denylist_identity() -> str:
    """Verify the shipped rules against the bytes read at import."""
    if hashlib.sha256(_read_denylist()).hexdigest() != _DENY_LIST.digest:
        raise ValueError("Parse denylist changed since loading")
    return _DENY_LIST.digest


def is_denied(surface: str, entity_ids: Collection[str] = ()) -> bool:
    """Return True if *surface* matches a deny-listed word, ignoring case.

    Args:
        surface: Raw span surface from the automaton hit.
        entity_ids: The entities with this name. Some words are only denied for the
            bundled ones.

    Returns:
        True when the casefolded surface is in the deny set.
    """
    word = surface.casefold()
    owners = _DENY_LIST.owners.get(word)
    return word in _DENY_LIST.terms and (
        owners is None or owners.issuperset(entity_ids)
    )


def is_name_in_other_language(raw: str, start: int, end: int) -> bool:
    """Whether ``raw[start:end]`` is a denied word that the text uses as a name.

    "Island" is Iceland in "Die Regierung von Island", because "von" is German. It is
    no name in small letters, beside another word with a capital, as in "Prince Edward
    Island har" and "Island Records", and where the text is English.
    """
    surface = raw[start:end]
    words = _DENY_LIST.other_languages.get(surface.casefold())
    if words is None or not (surface.istitle() or surface.upper() == surface.lower()):
        return False
    if not _HYPHENS.isdisjoint(raw[max(0, start - 1) : start] + raw[end : end + 1]):
        return False
    before = raw[max(0, start - _LANGUAGE_REACH) : start]
    after = raw[end : end + _LANGUAGE_REACH]
    # A text can break its lines anywhere, so the English words of the next one count.
    is_english = not _DENY_LIST.english.isdisjoint(_small_words(f"{before} {after}"))
    before = _LINE_END.split(before)[-1]
    after = _LINE_END.split(after, maxsplit=1)[0]
    found = _WORD_BEFORE.search(before), _WORD_AFTER.match(after)
    previous, following = (word[1] if word else "" for word in found)
    # German has "an" too, so the English list leaves it out.
    if is_english or previous == "an":
        return False
    if any(
        word[:1].isupper()
        and word.casefold() not in words.before | words.near
        and not is_denied(word)
        for word in (previous, following)
    ):
        return False
    # Arabic writes "and" and "so" as the first letter of the next word.
    joined = previous[1:] if previous[:1] in _ARABIC_CONJUNCTIONS else previous
    return not words.before.isdisjoint(
        (previous.casefold(), joined)
    ) or not words.near.isdisjoint(_small_words(f"{before} {after}"))


def _stands_for_other(
    raw: str, start: int, end: int, entity_ids: Collection[str]
) -> bool:
    """Whether the words near ``raw[start:end]`` show that it stands for something else.

    "CAN" is the Africa Cup of Nations in "la CAN 2019", and Canada in "Andreescu (CAN)
    bat Williams dans le premier set" and "les pays USA, CAN et MEX".
    """
    other = _DENY_LIST.other_capitals.get(raw[start:end])
    if (
        other is None
        or not other.owners.issuperset(entity_ids)
        or (
            not other.in_brackets
            and raw[start - 1 : start] == "("
            and raw[end : end + 1] == ")"
        )
        or _is_in_code_list(raw, start)
    ):
        return False
    return not other.near.isdisjoint(
        _LETTERS.findall(raw[max(0, start - _LANGUAGE_REACH) : end + _LANGUAGE_REACH])
    )


def _is_in_code_list(raw: str, start: int) -> bool:
    """Whether the code at *start* is in a list with a code that has one meaning."""
    first = max(0, start - _LANGUAGE_REACH)
    return any(
        listed.start() <= start - first < listed.end()
        and not _DENY_LIST.other_capitals.keys() >= {*_LETTERS.findall(listed[0])}
        for listed in _CODE_LIST.finditer(raw[first : start + _LANGUAGE_REACH])
    )


def _small_words(text: str) -> set[str]:
    """Return the words of *text* that are not in capitals, in small letters."""
    return {
        word.casefold()
        for word in _LETTERS.findall(text)
        if word.islower() or word.istitle()
    }


def is_word_in_capitals(
    raw: str, start: int, end: int, entity_ids: Collection[str]
) -> bool:
    """Whether ``raw[start:end]`` is an ordinary word in a run of capitals.

    It is when it is listed, and only spaces and quotation marks separate it from
    another word in capitals, as in "TURKEY AND GREECE", or when it is part of a
    contraction, as in "IT'S". A number counts beside "PM" alone, as in "3 PM":
    "CAN 2020" is a code and a year. In "sent to IT and FR" it is a code too. The words
    near "CAN" and "CAF" can show that they stand for something else than the bundled
    ones of *entity_ids*.
    """
    surface = raw[start:end]
    if _stands_for_other(raw, start, end, entity_ids):
        return True
    if surface not in _DENY_LIST.capitals:
        return False
    if raw[end : end + 1] in _APOSTROPHES and raw[end + 1 : end + 2].isupper():
        return True
    if start > 1 and raw[start - 1] in _APOSTROPHES and raw[start - 2].isupper():
        return True
    beside = (
        _WORD_AFTER.match(raw, end),
        _WORD_BEFORE.search(raw[max(0, start - _WORD_BEFORE_REACH) : start]),
    )
    return any(
        word is not None
        and (_in_capitals(word[1]) or (surface == "PM" and word[1].isdecimal()))
        for word in beside
    )


def _in_capitals(word: str) -> bool:
    return word.isupper() and sum(map(str.isalpha, word)) > 1


def reads_as_phrase(surface: str) -> bool:
    """Whether the capitals of *surface* allow it to be one of ``PHRASES``.

    "a new Mexico policy" is about Mexico, so a phrase starts with a capital or has
    none at all. A "the" before it does not count.
    """
    first, *rest = surface.split(maxsplit=1)
    name = rest[0] if first == "the" and rest else surface
    return name[0].isupper() or surface == surface.lower()
