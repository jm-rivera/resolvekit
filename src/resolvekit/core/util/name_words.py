"""Which words of a name identify its owner."""

from __future__ import annotations

import re
from itertools import dropwhile
from typing import Final

from resolvekit.core.util.normalization import fold_for_match

# The legal form at the end of a company's name.
LEGAL_SUFFIX: Final = re.compile(
    r",?\s*\b(?:"
    r"inc\.?|"
    r"incorporated|"
    r"corp\.?|"
    r"corporation|"
    r"ltd\.?|"
    r"limited|"
    r"llc\.?|"
    r"l\.l\.c\.?|"
    r"plc\.?|"
    r"ag|"
    r"gmbh|"
    r"sa|"
    r"s\.a\.?|"
    r"co\.?|"
    r"company"
    r")\s*$",
    re.IGNORECASE,
)

# Words that identify nothing, without accents. LEGAL_SUFFIX holds the other legal
# forms. "countries" ends the names of groups, as in "High income countries".
_FUNCTION_WORDS: Final = {
    "en": "a an and at by for from in of on or the to with",
    "fr": "au aux d de des du en et l la le les ou par pour sur",
    "es, pt": "al da das del do dos e el em las los para por y",
    "de, nl": "das dem den der die fur im und van von voor zu zum zur",
    "sv": "av for och",
}
_LEGAL_FORMS: Final = frozenset(
    {
        *("ab", "asa", "kgaa", "mbh", "nv", "oyj", "se", "spa"),
        *("companies", "group", "groupe", "holding", "holdings"),
    }
)
_ALL_FUNCTION_WORDS: Final = frozenset(" ".join(_FUNCTION_WORDS.values()).split())
_COMMON_WORDS: Final = _ALL_FUNCTION_WORDS | {"countries"}

_WORD: Final = re.compile(r"\w+")
_SPELT_OUT_PLC: Final = "public limited company"
_END_BRACKET: Final = re.compile(r"\s*(?:\([^()]*\)|\[[^\[\]]*\])\s*$")

# Fewest letters of a word cut short, and fewest identifying words in part of a name.
_CUT_WORD_LETTERS: Final = 3
_PART_OF_NAME_WORDS: Final = 3


def _is_legal_form(word: str) -> bool:
    return word in _LEGAL_FORMS or LEGAL_SUFFIX.fullmatch(word) is not None


def _identifies(word: str) -> bool:
    return word not in _COMMON_WORDS and not _is_legal_form(word)


def _words(text: str) -> list[str]:
    """Split *text* into words without accents.

    Neighbouring single letters are one word, so "U.S.", "U. S." and "U S" are all
    "us".
    """
    words: list[str] = []
    after_initial = False
    for word in _WORD.findall(fold_for_match(text).replace(_SPELT_OUT_PLC, "plc")):
        initial = len(word) == 1 and word.isalpha()
        if initial and after_initial:
            words[-1] += word
        else:
            words.append(word)
        after_initial = initial
    return words


def _identifying_words(words: list[str]) -> set[str]:
    """Return the words of a name that identify its owner.

    The name "E.ON SE" has only common words. They all count then, except for the
    legal form.
    """
    return (
        {word for word in words if _identifies(word)}
        or {word for word in words if not _is_legal_form(word)}
        or set(words)
    )


def _held(typed: list[str], needed: set[str]) -> set[str]:
    """Return the *needed* words that were typed. The last one may be cut short."""
    held = needed.intersection(typed)
    if len(typed) > 1 and len(typed[-1]) >= _CUT_WORD_LETTERS:
        held.update(word for word in needed if word.startswith(typed[-1]))
    return held


def is_whole_name(text: str, name: str) -> bool:
    """Tell whether *text* leaves out only words of *name* that identify nothing.

    Those are function words, legal forms, and "countries". "Canon" is the whole
    name of Canon Inc.
    """
    needed = _identifying_words(_words(name))
    return bool(needed) and _held(_words(text), needed) == needed


def identifies_owner(text: str, name: str) -> bool:
    """Tell whether *text*, which consists of words of *name*, identifies its owner.

    It does when it is the whole name, or holds at least three identifying words of
    the name and at least half of them. "Croatian Civil Aviation" identifies the
    Croatian Civil Aviation Agency, and "Aviation" does not.

    The last word of *text* may be cut short, as in "European Uni".
    """
    needed = _identifying_words(_words(name))
    held = _held(_words(text), needed)
    return is_whole_name(text, name) or (
        len(held) >= _PART_OF_NAME_WORDS and 2 * len(held) >= len(needed)
    )


def starts_name(text: str, name: str) -> bool:
    """Tell whether *name* begins with the words of *text*, as "Samsung" does.

    A function word before either is skipped. *text* needs an identifying word.
    """
    typed, stored = (
        list(dropwhile(_ALL_FUNCTION_WORDS.__contains__, _words(value)))
        for value in (text, name)
    )
    return any(map(_identifies, typed)) and stored[: len(typed)] == typed


def without_end_bracket(name: str) -> str:
    """Return *name* without a bracket at its end, such as an acronym."""
    return _END_BRACKET.sub("", name)


__all__ = [
    "LEGAL_SUFFIX",
    "identifies_owner",
    "is_whole_name",
    "starts_name",
    "without_end_bracket",
]
