"""Other ways to write one name, such as "Netherlands (the)" for "the Netherlands"."""

import re
from collections.abc import Iterator
from functools import lru_cache
from itertools import chain, pairwise, product
from operator import itemgetter
from typing import Final

from resolvekit._core.util.name_words import (
    ABBREVIATIONS,
    REGION_CODES,
    ROMAN_NUMERALS,
    SAINT_WORDS,
    SHORT_FORMS,
    in_other_numerals,
    number_in_digits,
)
from resolvekit._core.util.normalization import without_accents

# Characters that are not seen: control characters, marks of the direction of text, and
# the byte order mark that a CSV file can begin with.
UNSEEN: Final = dict.fromkeys(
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
NARROW: Final = {code: chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)}
QUOTES: Final = (
    '"\uff02\u201c\u201d\u201e\u00ab\u00bb\u2039\u203a\u300c\u300d\u300e\u300f'
)
_APOSTROPHES: Final = "'\u2019"
_STOPS: Final = ".,;:!?\u3001\u3002\uff01\uff0c\uff0e\uff1a\uff1b\uff1f"
_QUOTED: Final = re.compile(rf"[{QUOTES}]([^{QUOTES}]+)[{QUOTES}][{_STOPS}]*")
_SINGLE_QUOTED: Final = re.compile(rf"['\u2018\u201a](.*\S.*)['\u2019][{_STOPS}]*")
_END_STOP: Final = re.compile(rf"(?<=[^\s{_STOPS}])\s*[{_STOPS}]+$")

# "(1)", "[a]", "(1,2)" and "[1][2]", after a name in a published table.
_NOTE: Final = r"(?:\d{1,2}|[a-z])"
_NOTE_MARKS: Final = re.compile(
    rf"(?<=\S)(?:\s*[(\[]\s*{_NOTE}(?:\s*,\s*{_NOTE})*\s*[)\]])+[\s{_STOPS}]*$"
)

# These, asterisks, daggers, raised digits and full stops, in any order.
_CLOSING_MARKS: Final = re.compile(
    rf"(?<=\S)(?:\s*(?:[*\u2020\u2021\u2070\u00b9\u00b2\u00b3\u2074-\u2079{_STOPS}]"
    rf"|[(\[]\s*{_NOTE}(?:\s*,\s*{_NOTE})*\s*[)\]]))+\s*$"
)

_ARTICLE: Final = re.compile(r"the\s+(?=\S)", re.IGNORECASE)
_ARTICLE_AT_END: Final = re.compile(
    r"(?<=\S)\s*(?:,\s*the|\(\s*the\s*\))$", re.IGNORECASE
)
# The French and Spanish articles, in small letters: "la France", but not "La Paz".
_FOREIGN_ARTICLE: Final = re.compile(
    r"(?:(?:le|la|les|el|los|las)\s+|l['\u2019]\s*)(?=[^\W\d_])"
)
_FOREIGN_ARTICLE_AT_END: Final = re.compile(
    r"(?<=\S)\s*(?:,\s*|\(\s*)(?P<article>le|la|les|el|los|las|l['\u2019])\s*\)?$"
)
_COUNTRY_LABEL: Final = re.compile(r"(?<=\S)\s*\(\s*country\s*\)$", re.IGNORECASE)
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

_ABBREVIATION: Final = re.compile(
    # Without "a", a dotless i would count as the "i" of "is.". With a capital, "Is" at
    # the end of a name needs no full stop, as in "Cook Is" and "Falkland Is (Malvinas)".
    rf"\b((?ai:{'|'.join(ABBREVIATIONS)})(?=\.)|(?<=\s)I[Ss](?=\s\(|$))\.?(?=\s|$)"
)
# What "S." can also stand for as the first word of a name.
_SAINT: Final = (*SAINT_WORDS, "st.", "são")
_SAINT_IN_NAME: Final = re.compile(r"\b(?ai:saint\b|st\b\.?)(?=\s)")
_WRITTEN_SHORT: Final = {
    form: (long, short, f"{short}.")
    for short, long in SHORT_FORMS.items()
    if short != "st"
    for form in (short, long)
}
_SHORT_OR_LONG: Final = re.compile(
    rf"\b((?ai:{'|'.join(_WRITTEN_SHORT)}))\b\.?(?=\s|$)"
)
# "Alphabet Inc. (Class A)", in lists of shares.
_SHARE_CLASS: Final = re.compile(r"(?<=\S)\s*\(class [a-c]\)$", re.IGNORECASE)
_MOST_ABBREVIATIONS: Final = 3
# "Peoples' Republic" and "People Republic" for "People's Republic".
_PEOPLES: Final = re.compile(
    r"\b(people)(?:s['\u2019]?)?(?=\s(?:dem(?:ocratic)?|rep(?:ublic)?|socialist)\b)",
    re.IGNORECASE,
)
_AFTER_PEOPLES: Final = frozenset({"democratic", "republic", "socialist"})
# "N Korea" and "N.Korea" for "N. Korea".
_POINT_BEFORE_NAME: Final = re.compile(
    r"(?<![\w.'\u2019])([nsewNSEW])(?:\.\s*|\s+)(?=[^\W\d_]{2})"
)

# One word for all that stand for each other in :func:`other_forms`.
_SAME_WORD: Final = {
    **{
        word: words[0]
        for short, words in ABBREVIATIONS.items()
        for word in (short, *words)
    },
    **SHORT_FORMS,
    **{f"{point}ern": point for point in ("north", "south", "east", "west")},
    # "S." stands for both.
    **dict.fromkeys(SAINT_WORDS, "south"),
    "&": "and",
    "&amp;": "and",
}
_LEFT_OUT: Final = frozenset({"the", "of"})
# The words in small letters that do not say themselves.
_SAY_ANOTHER: Final = frozenset({*_LEFT_OUT, *_SAME_WORD, *ROMAN_NUMERALS})
# A word, the initials of several, or an "&".
_KEY_WORD: Final = re.compile(
    r"(?:[^\W\d_]\.\s?)+[^\W\d_]\b\.?|[^\W_]+(?:['\u2019][^\W_]+)*|&(?:amp;)?"
)
_NO_LETTER: Final = re.compile(r"['.\s]")

# "HOUSTON TX", "Houston, TX 77002" and "Ottawa ON K1A 0B1".
_REGION_AT_END: Final = re.compile(
    rf"(?P<place>[^,]*[^\W\d_]{{2}}[^,]*?)(?:\s*,\s*|\s+)(?P<code>{'|'.join(REGION_CODES)})"
    r"(?:\s+(?:\d{5}(?:-\d{4})?|\d{4}|[a-z]\d[a-z]\s?\d[a-z]\d))?",
    re.IGNORECASE,
)
# "African Development Bank (AfDB)" and "AfDB - African Development Bank".
_IN_BRACKETS: Final = re.compile(r"([^()]+?)\s*\(([^()]+)\)")
# Not "+", "#" and "&", which are part of names, or marks that belong to a letter.
_MARKS: Final = rf"[\s{QUOTES}{_APOSTROPHES}\u2018{_STOPS}()\[\]{{}}<>*\u2020\u2021/|_\u2013\u2014-]+"
_OUTER_MARKS: Final = re.compile(rf"^{_MARKS}|{_MARKS}$")
_AFTER_DASH: Final = re.compile(r"\s+[-\u2013\u2014]\s+")
# "Ceylon (now Sri Lanka)", "Ceylon, now Sri Lanka" and "Myanmar (formerly Burma)".
_OTHER_TIME: Final = (
    r"(?:now|today|formerly|previously)(?:\s+(?:called|known\s+as))?\s+|ex[-\s]\s*"
)
_NAME_OF_OTHER_TIME: Final = re.compile(
    rf"([^(),]+?)\s*(?:\(\s*(?:{_OTHER_TIME})([^()]+)\)|,\s*(?:{_OTHER_TIME})([^(),]+))",
    re.IGNORECASE,
)


def unwrapped(text: str) -> str:
    """Return *text* without quotation marks around the whole and unseen characters."""
    shown = " ".join(text.translate(UNSEEN).split()).strip(_JOINERS)
    quoted = _QUOTED.fullmatch(shown) or _SINGLE_QUOTED.fullmatch(shown)
    return quoted[1].strip() if quoted else shown


def plain_text(text: str) -> str:
    """Return *text* without what a file or keyboard put around it.

    That is what :func:`unwrapped` leaves out, and the width of full-width letters.
    """
    return unwrapped(text).translate(NARROW)


def without_end_stop(text: str) -> str:
    """Return *text* without the punctuation at its end: "Kenya." or "Kenya!"."""
    return _END_STOP.sub("", text)


def without_country_label(text: str) -> str:
    """Return *text* without "(country)" at its end, as in "Micronesia (country)"."""
    return _COUNTRY_LABEL.sub("", text)


def without_note_marks(text: str) -> str:
    """Return *text* without footnote marks in brackets at its end: "Kenya (1)"."""
    return _NOTE_MARKS.sub("", text)


def without_closing_marks(text: str) -> str:
    """Return *text* without footnote marks and full stops at its end: "Kenya*."."""
    return unwrapped(_CLOSING_MARKS.sub("", text))


def bare_forms(text: str) -> frozenset[str]:
    """Return *text* without the marks that a table adds, with and without "the".

    These are a footnote mark at the end, and brackets, quotation marks, dashes and
    punctuation around the whole.
    """
    bare = _OUTER_MARKS.sub("", without_closing_marks(plain_text(text)))
    article = _ARTICLE.match(bare)
    return frozenset({bare, bare[article.end() :] if article else bare})


def name_and_short_name(text: str) -> tuple[str, str] | None:
    """Split "World Bank (WB)", "WB - World Bank" and the like, the long part first.

    "Ceylon (now Sri Lanka)" and "Ceylon, now Sri Lanka" are split too, and their parts
    may have one length. Returns None for a text without exactly two such parts.
    """
    if dated := _NAME_OF_OTHER_TIME.fullmatch(text.strip()):
        parts = (dated[1], dated[2] or dated[3])
        short, long = sorted(map(str.strip, parts), key=len)
        return (long, short) if short else None
    bracketed = _IN_BRACKETS.fullmatch(text.strip())
    parts = bracketed.groups() if bracketed else _AFTER_DASH.split(text.strip())
    if len(parts) != 2 or len(parts[0]) == len(parts[1]):
        return None
    short, long = sorted(map(str.strip, parts), key=len)
    return (long, short) if short else None


# A place, its district, region and country, and a comma in two of the names.
_MOST_PARTS: Final = 6


def places_and_areas(text: str) -> Iterator[tuple[str, tuple[str, ...]]]:
    """Yield the ways to read *text* as a place and the areas around it.

    "Munich, Bavaria, Germany" is "Munich, Bavaria" in Germany, or else "Munich" in
    Bavaria and in Germany. Any method that reads such a text can use this. Whether the
    parts are names, and whether the areas hold the place, is for the caller to find out.
    A text with more than six parts is a list.

    The code of a state, as in "Toledo, OH", names no area. Several are also codes of
    countries, and the places of those states are stored with them.
    """
    parts = [part.strip() for part in text.split(",")]
    if not all(parts) or len(parts) > _MOST_PARTS:
        return
    for at in range(len(parts) - 1, 0, -1):
        areas = tuple(parts[at:])
        if REGION_CODES.isdisjoint(without_end_stop(area).upper() for area in areas):
            name = ", ".join(parts[:at])
            # The name of an area can have a comma: "Seoul, Korea, Republic of".
            for ways in dict.fromkeys(((", ".join(areas),), areas)):
                yield name, ways


def other_forms(text: str) -> Iterator[tuple[str, ...]]:
    """Yield *text* as the same name is written elsewhere, the closest form first.

    The forms differ in the article "the", or a French or Spanish one, in the order of a
    name such as "Korea (Republic of)", in "&" for "and", in a Roman numeral for a
    number, in the full stops of initials or at the end, in the apostrophe of
    "People's", in "St" for "Saint" and the like, in common abbreviations with a full
    stop, and in the comma and the postcode of "HOUSTON TX 77002". Each item holds the
    readings of one form, which are several for an abbreviation such as "Is.", islands
    or island, or a first "S.", south or saint. "Southern" is a later form than "south".
    "N Korea" is read as "N. Korea". A form is only worth something when it is a stored
    name.
    """
    given = " ".join(text.split())
    seen = {given}
    closed_text = without_end_stop(given)
    without_class = _SHARE_CLASS.sub("", closed_text)
    if without_class not in seen:
        # The search below starts from this form too, but does not give it by itself.
        seen.add(without_class)
        yield (without_class,)
    texts = dict.fromkeys((given, closed_text, without_class))
    texts |= dict.fromkeys(_PEOPLES.sub(r"\1's", written) for written in [*texts])
    # Most of these are the same for most texts.
    for ordered in dict.fromkeys(chain.from_iterable(map(_orders, texts))):
        closed = _SPACED_INITIALS.sub("", ordered)
        without_stops = _INITIALS.sub(_without_stops, closed)
        for words in dict.fromkeys((ordered, closed, without_stops)):
            found = ((words,), _short_or_long(words), *_written_out(words))
            for readings in dict.fromkeys(found):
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


def words_of(text: str) -> tuple[list[re.Match[str]], list[str]]:
    """Return the words of a name, and what each says there.

    Words that :func:`other_forms` puts for each other say the same: "N." and "Northern"
    both say "north", and "S.", "Saint" and "Southern" say "south". "the" and "of" say
    nothing, which is "". Two texts that say the same can be one name. Not all are, so
    ask ``resolve()``.
    """
    words = [*_KEY_WORD.finditer(text)]
    says = [*map(_says, map(itemgetter(0), words))]
    for at, (word, after) in enumerate(pairwise(says)):
        # "People Republic" for "People's Republic", whose apostrophe does not count.
        if word == "people" and after in _AFTER_PEOPLES:
            says[at] = "peoples"
    return words, says


def said_by(text: str) -> list[str]:
    """Return what the words of a name say, without those that say nothing."""
    words = text.split()
    if (
        text.isascii()
        and text.islower()
        and text.replace(" ", "").isalpha()
        and _SAY_ANOTHER.isdisjoint(words)
    ):
        # Most names are such, and a data pack can have a million of them.
        return words
    return [*filter(None, map(_says, _KEY_WORD.findall(text)))]


@lru_cache(maxsize=4096)
def _says(word: str) -> str:
    if word.isascii() and word.isalpha():
        word = word.casefold()
    else:
        word = _NO_LETTER.sub("", without_accents(word))
    if word in _LEFT_OUT:
        return ""
    return _SAME_WORD.get(word) or number_in_digits(word) or word


def _orders(text: str) -> Iterator[str]:
    yield text
    if region := _REGION_AT_END.fullmatch(text):
        yield f"{region['place']}, {region['code']}"
    name = _ARTICLE_AT_END.sub("", text)
    if name != text:
        yield f"the {name}"
    elif ended := _FOREIGN_ARTICLE_AT_END.search(text):
        name = text[: ended.start()]
        article = ended["article"]
        yield (
            f"{article}{name}"
            if len(article) == 2 and article[1] in _APOSTROPHES
            else f"{article} {name}"
        )
    inverted = _INVERTED.fullmatch(name)
    if inverted is not None:
        opening = inverted["after"] or inverted["within"]
        if _OPEN_END.search(opening):
            name = f"{opening} {inverted['name']}"
            yield name
    name = _ARTICLE.sub("", name, count=1) if _ARTICLE.match(name) else name
    if (article := _FOREIGN_ARTICLE.match(name)) and name[article.end()].isupper():
        name = name[article.end() :]
    if len(name) >= _SHORTEST_UNCAPITALIZED or name.isupper():
        yield name


def _without_stops(initials: re.Match[str]) -> str:
    return initials[0].replace(".", "")


def _short_or_long(text: str) -> tuple[str, ...]:
    """Return *text* with each word of ``SHORT_FORMS`` written long, short and with a stop.

    "Saint" is written apart from the others, as in "St Mary National Hospital".
    """
    if " " not in text:
        return (text,)  # "MT" is Malta.
    saints = {_SAINT_IN_NAME.sub(saint, text) for saint in ("saint", "st", "st.")}
    return tuple(
        dict.fromkeys(
            _SHORT_OR_LONG.sub(
                lambda found, at=at: _WRITTEN_SHORT[found[1].casefold()][at], written
            )
            for written in sorted(saints)
            for at in range(3)
        )
    )


def _written_out(text: str) -> Iterator[tuple[str, ...]]:
    """Yield the readings of the abbreviations in *text*, "southern" after "south".

    A single letter N, S, E or W before a name is a point of the compass, also without
    its full stop. A first "S" can be Saint too.
    """
    parts = _ABBREVIATION.split(_POINT_BEFORE_NAME.sub(r"\1. ", text))
    if not 1 < len(parts) <= 2 * _MOST_ABBREVIATIONS + 1 or not re.search(
        r"\w", "".join(parts[::2])
    ):
        return
    choices = [
        ABBREVIATIONS[part.casefold()] if place % 2 else (part,)
        for place, part in enumerate(parts)
    ]
    if not parts[0] and parts[1].casefold() == "s":
        choices[1] += _SAINT
    if parts[-2] in ("Is", "IS"):
        choices[-2] += (parts[-2],)  # A name can end in the word: "N. Tech IS".
    yield tuple(map("".join, product(*choices)))
    points = [at for at in range(1, len(parts), 2) if parts[at].casefold() in "nsew"]
    for at in points:
        choices[at] += (f"{choices[at][0]}ern",)
    if points:
        yield tuple(map("".join, product(*choices)))


__all__ = [
    "bare_forms",
    "name_and_short_name",
    "other_forms",
    "plain_text",
    "said_by",
    "unwrapped",
    "without_closing_marks",
    "without_country_label",
    "without_end_stop",
    "without_note_marks",
    "words_of",
]
