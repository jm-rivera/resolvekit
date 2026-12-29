"""Which words of a name identify its owner."""

from __future__ import annotations

import re
from itertools import dropwhile, takewhile
from typing import Final

from resolvekit.core.util.normalization import fold_for_match

# Common legal forms, without accents and punctuation. Source: the terms by type and
# country of cleanco 2.3, https://github.com/psolin/cleanco (cleanco/termdata.py).
_LEGAL_FORMS_BY_LANGUAGE: Final = {
    "en": "co company corp corporation inc incorporated limited llc llp lp ltd plc "
    "pte pty pvt",
    "de": "ag ev gmbh kg kgaa mbh",
    "nl": "bv bvba nv",
    "fr": "sa sarl sas sasu sca",
    "es, pt": "cv lda ltda sab sl",
    "it": "spa srl",
    "Nordic languages": "ab aps as asa oy oyj",
    "ms": "bhd sdn",
    "ru": "oao ooo",
    "EU": "se",
}
_LEGAL_FORMS: Final = frozenset(" ".join(_LEGAL_FORMS_BY_LANGUAGE.values()).split())
_LEGAL_SUFFIX: Final = re.compile(
    # The letters of an abbreviation may have full stops or a slash between them.
    r"(?<=\S)(?:[\s,]+(?:"
    + "|".join("[./]?".join(form) for form in sorted(_LEGAL_FORMS))
    + r")\.?)+\s*$",
    re.IGNORECASE,
)

# Words that identify nothing, without accents. "countries" ends the names of groups,
# as in "High income countries".
_FUNCTION_WORDS: Final = {
    "en": "a an and at by for from in of on or the to with",
    "fr": "au aux d de des du en et l la le les ou par pour sur",
    "es, pt": "al da das del do dos e el em las los para por y",
    "de, nl": "das dem den der die fur im und van von voor zu zum zur",
    "sv": "av for och",
}
_ALL_FUNCTION_WORDS: Final = frozenset(" ".join(_FUNCTION_WORDS.values()).split())
_BEFORE_NAME: Final = _ALL_FUNCTION_WORDS | {"ab"}
_COMMON_WORDS: Final = _ALL_FUNCTION_WORDS | {
    *("companies", "countries", "group", "groupe", "holding", "holdings")
}
_NEVER_IDENTIFY: Final = _COMMON_WORDS | _LEGAL_FORMS

# Kinds of organization. Each begins the names of many, as in "Bank of America".
_KINDS_BY_LANGUAGE: Final = {
    "en": "agency association authority bank board bureau center centre commission "
    "committee council department federation foundation fund institute ministry office "
    "organisation organization society trust union university",
    "fr": "banque fondation",
    "es, it, pt": "banca banco fundacion",
}
_KINDS: Final = frozenset(" ".join(_KINDS_BY_LANGUAGE.values()).split())

_WORD: Final = re.compile(r"[^\W_]+")
_POSSESSIVE: Final = re.compile(r"['\u2019]s\b")
_SPELT_OUT_PLC: Final = "public limited company"
_BRACKET: Final = re.compile(r"[()\[\]]")
_END_BRACKET: Final = re.compile(r"\s*(?:\([^()]*\)|\[[^\[\]]*\])\s*$")

# Fewest letters of a word cut short, and fewest identifying words in part of a name.
_CUT_WORD_LETTERS: Final = 3
_PART_OF_NAME_WORDS: Final = 3


def _words(text: str) -> list[str]:
    """Split *text* into words without accents.

    Neighbouring single letters are one word, so "U.S.", "U. S." and "U S" are all
    "us". The "s" of "children's" is left out.
    """
    folded = _POSSESSIVE.sub("", fold_for_match(text))
    words: list[str] = []
    after_initial = False
    for word in _WORD.findall(folded.replace(_SPELT_OUT_PLC, "plc")):
        initial = len(word) == 1 and word.isalpha()
        if initial and after_initial:
            words[-1] += word
        else:
            words.append(word)
        after_initial = initial
    return words


def _split_legal_form(name: str) -> tuple[list[str], list[str]]:
    """Split *name* into its words and the legal forms at its end.

    Common words between the forms stay with the name, and a bracket ends a name too.
    The "SAS" of "SAS Institute" is no legal form.
    """
    rest: list[str] = []
    forms: list[str] = []
    for part in _BRACKET.split(name):
        words = _words(part)
        tail = list(takewhile(_NEVER_IDENTIFY.__contains__, reversed(words)))
        end = len(words) - len(tail)
        rest += words[:end]
        for word in words[end:]:
            (forms if word in _LEGAL_FORMS else rest).append(word)
    return rest, forms


def _identifying_words(name: str) -> set[str]:
    """Return the words of *name* that identify its owner.

    Some names have only common words. All of them count then, as in "E.ON SE", and
    with a single one the legal form counts too, as in "On AG".
    """
    words, _ = _split_legal_form(name)
    return {word for word in words if word not in _COMMON_WORDS} or set(
        words if len(words) > 1 else _words(name)
    )


def _held(typed: list[str], needed: set[str]) -> set[str]:
    """Return the *needed* words that were typed. The last one may be cut short."""
    held = needed.intersection(typed)
    if len(typed) > 1 and len(typed[-1]) >= _CUT_WORD_LETTERS:
        held.update(word for word in needed if word.startswith(typed[-1]))
    return held


def identifies_owner(text: str, name: str) -> bool:
    """Tell whether *text*, which consists of words of *name*, identifies its owner.

    It does when the words it leaves out identify nothing: function words, legal
    forms, "group" and "countries". "Canon" identifies Canon Inc. It also does with at
    least three identifying words of the name and at least half of them. "Croatian
    Civil Aviation" identifies the Croatian Civil Aviation Agency, and "Aviation" does
    not.

    The last word of *text* may be cut short, as in "European Uni".
    """
    needed = _identifying_words(name)
    held = _held(_words(text), needed)
    if held == needed:
        return bool(needed)
    return len(held) >= _PART_OF_NAME_WORDS and 2 * len(held) >= len(needed)


def starts_name(text: str, name: str) -> bool:
    """Tell whether *name* begins with the words of *text*, as "Samsung" does.

    A function word before either is skipped, and so is "AB", which Swedish companies
    may put first, as in "AB Volvo". *text* needs a word that is neither a
    common word nor a kind of organization, so "The Bank" does not start "The Bank of
    New York Mellon".
    """
    typed, stored = (
        list(dropwhile(_BEFORE_NAME.__contains__, _words(value)))
        for value in (text, name)
    )
    return (
        not (_NEVER_IDENTIFY | _KINDS).issuperset(typed)
        and stored[: len(typed)] == typed
    )


def adds_legal_form(text: str, name: str) -> bool:
    """Tell whether *text* ends in a legal form and *name* does not.

    "Canon Ltd" adds one to "Canon", and "Danone Ltd" none to "Danone SAS".
    """
    return bool(_split_legal_form(text)[1]) and not _split_legal_form(name)[1]


def without_legal_form(name: str) -> str:
    """Return *name* without the legal forms at its end, such as "Co., Ltd.".

    "The Company" stays whole, because "The" identifies nothing.
    """
    rest = _LEGAL_SUFFIX.sub("", name)
    words = _words(rest)
    return name if len(words) == 1 and words[0] in _COMMON_WORDS else rest


def without_end_bracket(name: str) -> str:
    """Return *name* without a bracket at its end, such as an acronym."""
    return _END_BRACKET.sub("", name)


__all__ = [
    "adds_legal_form",
    "identifies_owner",
    "starts_name",
    "without_end_bracket",
    "without_legal_form",
]
