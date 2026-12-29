"""Which words of a name identify its owner."""

from __future__ import annotations

import re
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
_LEGAL_FORMS: Final = (
    "ab asa kgaa nv oyj se spa companies group groupe holding holdings"
)
_COMMON_WORDS: Final = frozenset(
    " ".join([*_FUNCTION_WORDS.values(), _LEGAL_FORMS, "countries"]).split()
)

_WORD: Final = re.compile(r"\w+")
_SPELT_OUT_PLC: Final = "public limited company"
_INITIALS: Final = re.compile(r"\b(?:\w\.){2,}")

# Fewest letters of a word cut short, and fewest identifying words in part of a name.
_CUT_WORD_LETTERS: Final = 3
_PART_OF_NAME_WORDS: Final = 3


def _identifies(word: str) -> bool:
    return word not in _COMMON_WORDS and LEGAL_SUFFIX.fullmatch(word) is None


def _words(text: str) -> list[str]:
    """Split *text* into words without accents, keeping "S.A." as one word."""
    folded = fold_for_match(text).replace(_SPELT_OUT_PLC, "plc")
    joined = _INITIALS.sub(lambda m: m[0].replace(".", "") + " ", folded)
    return _WORD.findall(joined)


def identifies_owner(text: str, name: str) -> bool:
    """Tell whether *text*, which consists of words of *name*, identifies its owner.

    It does when the words it leaves out identify nothing: function words, legal
    forms, and "countries". It also does when it holds at least three identifying
    words of the name and at least half of them. "Canon" identifies Canon Inc., and
    "Aviation" does not identify the Croatian Civil Aviation Agency.

    The last word of *text* may be cut short, as in "European Uni".
    """
    typed = _words(text)
    needed = {word for word in _words(name) if _identifies(word)}
    held = needed.intersection(typed)
    if len(typed) > 1 and len(typed[-1]) >= _CUT_WORD_LETTERS:
        held.update(word for word in needed if word.startswith(typed[-1]))
    if not held:
        return False
    return held == needed or (
        len(held) >= _PART_OF_NAME_WORDS and 2 * len(held) >= len(needed)
    )


__all__ = ["LEGAL_SUFFIX", "identifies_owner"]
