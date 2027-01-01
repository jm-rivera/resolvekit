"""Which words of a name identify its owner."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from functools import lru_cache, partial
from itertools import dropwhile, groupby, product
from typing import Final, Literal

from rapidfuzz import fuzz
from rapidfuzz.distance import OSA

from resolvekit._core.util.normalization import fold_for_match, without_accents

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
# What companies of several of these languages have. "SE" is for the whole EU. In
# English, Finnish companies call themselves "Corporation" or "Plc".
_ALSO_IN: Final = {
    "co": frozenset(_LEGAL_FORMS_BY_LANGUAGE),
    "oyj": frozenset({"en"}),
    "sa": frozenset({"es, pt"}),
    "se": frozenset(_LEGAL_FORMS_BY_LANGUAGE) - {"en", "ms", "ru"},
    "srl": frozenset({"es, pt"}),
}
_LANGUAGES_OF_FORM: Final = {
    form: _ALSO_IN.get(form, frozenset()) | {language}
    for language, forms in _LEGAL_FORMS_BY_LANGUAGE.items()
    for form in forms.split()
}
# The forms that names have in full, and the abbreviation of each.
_LEGAL_FORMS_IN_FULL: Final = {
    "aktiebolag": "ab",
    "aktiengesellschaft": "ag",
    "besloten vennootschap": "bv",
    "gesellschaft mit beschränkter haftung": "gmbh",
    "kommanditgesellschaft auf aktien": "kgaa",
    "limited liability company": "llc",
    "naamloze vennootschap": "nv",
    "public limited company": "plc",
    "sociedad anónima": "sa",
    "societas europaea": "se",
    "società per azioni": "spa",
    "société anonyme": "sa",
}
_FORMS_WITHOUT_ACCENTS: Final = {
    without_accents(form): short for form, short in _LEGAL_FORMS_IN_FULL.items()
}
# One or more legal forms after a name, at the end or before a bracket. "AG" alone and
# the "SAS" of "SAS Institute" are names.
_LEGAL_SUFFIX: Final = re.compile(
    # The letters of an abbreviation may have full stops or a slash between them.
    r"(?<=\S)(?:[\s,&/]+(?:(?:and|de|und)\s+)?(?:"
    + "|".join(_LEGAL_FORMS_IN_FULL | _FORMS_WITHOUT_ACCENTS)
    + "|"
    + "|".join("[./]?".join(form) for form in sorted(_LEGAL_FORMS))
    + r")\.?)+(?=\s*(?:[()\[\]]|$))",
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
_GROUP_WORDS: Final = frozenset(
    {"companies", "countries", "group", "groupe", "holding", "holdings"}
)
_BEFORE_NAME: Final = _ALL_FUNCTION_WORDS | {"ab"}
_COMMON_WORDS: Final = _ALL_FUNCTION_WORDS | _GROUP_WORDS
_NEVER_IDENTIFY: Final = _COMMON_WORDS | _LEGAL_FORMS

# "And" in the languages above, and in Italian, Portuguese, Swahili and Slavic ones.
_CONJUNCTIONS: Final = frozenset({"and", "e", "et", "i", "na", "och", "und", "y"})
# "And" in other languages that use the Latin script, without accents, from the list
# patterns of CLDR 49. Longer words, such as the Irish "agus", would do nothing, because
# the search for corrections does not find a name with so many wrong letters. "Be"
# (Prussian) and "we" (Turkmen) are left out, because they are English words that can
# tell names apart.
_FOREIGN_CONJUNCTIONS_BY_LANGUAGE: Final = {
    "ak": "ne",
    "az, tr": "ve",
    "br": "ha",
    "ceb": "ug",
    "da, fo, is, nb, nn": "og",
    "dsb, hsb, sk": "a",
    "eo": "kaj",
    "et, fi, se": "ja",
    "eu": "eta",
    "hu": "es",
    "id, ms": "dan",
    "jv": "lan",
    "kab, rif": "d",
    "kek": "ut",
    "kgp": "kar",
    "ku, mt, rm": "u",
    "kxv": "ade",
    "ln": "mpe",
    "lt": "ir",
    "lv": "un",
    "ro": "si",
    "so": "iyo",
    "sq": "dhe",
    "to": "mo",
    "uz, vi": "va",
    "yo": "ati",
}
_FOREIGN_CONJUNCTIONS: Final = frozenset(_FOREIGN_CONJUNCTIONS_BY_LANGUAGE.values())
# The one-letter words that are labels in a text that is all in capitals: "VITAMIN D".
# "E", "I" and "Y" are more often "and" there, as in "BOSNIA E HERZEGOVINA".
_LABELS_IN_CAPITALS: Final = frozenset({"a", "d", "u"})
_AND_SIGN: Final = re.compile(r"(?<=\s)&(?=\s)")
# What each abbreviation can stand for in the name of a place or organization.
ABBREVIATIONS: Final = {
    "am": ("american",),
    "amer": ("american",),
    "dem": ("democratic",),
    "e": ("east",),
    "eq": ("equatorial",),
    "equat": ("equatorial",),
    "fed": ("federated", "federal"),
    "is": ("islands", "island"),
    "isl": ("islands", "island"),
    "n": ("north",),
    "rep": ("republic",),
    "s": ("south",),
    "w": ("west",),
}
# What a first "S." can stand for, without accents.
SAINT_WORDS: Final = ("saint", "st", "sao")
# Words that are often written short, also without a full stop.
SHORT_FORMS: Final = {
    "dept": "department",
    "dr": "doctor",
    "ft": "fort",
    "govt": "government",
    "intl": "international",
    "mt": "mount",
    "natl": "national",
    "pry": "primary",
    "st": "saint",
}
# The states of the United States and Australia, and the provinces of Canada, as they
# are written after the name of a town. Many are also codes of countries.
_REGIONS_BY_COUNTRY: Final = {
    # United States Postal Service, Publication 28, appendix B.
    "US": "AL AK AS AZ AR CA CO CT DE DC FL GA GU HI ID IL IN IA KS KY LA ME MD MA MI "
    "MN MS MO MT NE NV NH NJ NM NY NC ND MP OH OK OR PA PR RI SC SD TN TX UT VT VA VI "
    "WA WV WI WY",
    # Canada Post, Addressing guidelines.
    "CA": "AB BC MB NB NL NS NT NU ON PE QC SK YT",
    # Australia Post, Addressing guidelines.
    "AU": "ACT NSW NT QLD SA TAS VIC WA",
}
REGION_CODES: Final = frozenset(" ".join(_REGIONS_BY_COUNTRY.values()).split())
# Any of these counts as its word in a name that has the word. "St" is also a street.
_SHORT_WORDS: Final = {("rd", "road"), ("st", "street"), *SHORT_FORMS.items()} | {
    (short, word)
    for short, words in ABBREVIATIONS.items()
    if len(short) > 1
    for word in words
}
# "Gen." for "General".
_CUT_WORD: Final = re.compile(r"[^\W\d_]+(?=\.(?!\w))")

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
_HYPHEN: Final = re.compile(r"(?<=\w)-(?=\w)")
# The "l'" and "d'" before a French word.
_ELISION: Final = re.compile(r"\b[dl]'(?=\w)")
_POSSESSIVE: Final = re.compile(r"['\u2019]s\b")
_END_BRACKET: Final = re.compile(r"\s*(?:\([^()]*\)|\[[^\[\]]*\])\s*$")

_ORDINAL_SIGNS: Final = str.maketrans("ºª", "oa")
# "6B".
_NUMBER_AND_LETTER: Final = re.compile(r"\d+[^\W\d_]")
# A comma between thousands and a decimal mark belong to the number, but not the full
# stops of "30.12.2026". A Roman numeral is a whole word.
_THOUSANDS: Final = r"(?!0)\d{1,3}(?:,\d{3})+(?:\.\d+)?(?!\d)"
_NUMBER: Final = re.compile(
    _THOUSANDS + r"|(?<!\d[.,])\d+[.,]\d+(?![.,]?\d)"
    r"|(?<![\w.,])\.\d+(?![.,]?\d)"
    r"|\d+"
    # Without "a", the dotless and the dotted I of Turkish would count as "i".
    r"|(?<![^\W_])(?ai:(?=[ivx])x{0,3}(?:ix|iv|v?i{0,3}))(?![^\W_])"
)
_ROMAN_DIGITS: Final = {"i": 1, "v": 5, "x": 10}
_ROMAN_ONES: Final = ("", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX")
# Those that ``_NUMBER`` reads, in small letters.
ROMAN_NUMERALS: Final = frozenset(
    ("X" * tens + ones).lower() for tens in range(4) for ones in _ROMAN_ONES
)
_HIGHEST_ROMAN: Final = 39
_MOST_REWRITTEN: Final = 2

# Points of the compass in English, French, Spanish, Portuguese, Italian and German.
_DIRECTION_WORDS: Final = {
    "north": "north northern nord norte",
    "south": "south southern sud sur sul",
    "east": "east eastern est este leste ost",
    "west": "west western ouest oeste ovest",
}
_DIRECTIONS: Final = {
    word: (direction,)
    for direction, words in _DIRECTION_WORDS.items()
    for word in words.split()
} | {
    f"{first}{second}{ending}": (first, second)
    for first, second, ending in product(
        ("north", "south"), ("east", "west"), ("", "ern")
    )
}
# The same points in Chinese characters, which Japanese uses too. At the start they are a
# word, as in "北塞浦路斯" for Northern Cyprus. Inside a name they can give its sound, as in
# "印度尼西亚" for Indonesia.
_DIRECTION_CHARACTERS: Final = dict(zip("北南东東西", "北南东东西", strict=True))
# "N Korea" is compared as "north Korea", so that "South Korea" is closer than "Korea".
_POINT_LETTERS: Final = {point[0]: point for point in _DIRECTION_WORDS}
_POINT_LETTER: Final = re.compile(r"(?<![\w.'\u2019])[nsewNSEW](?=\s+[^\W\d_]{2})")

# Words that limit what a name stands for.
_LIMITS: Final = frozenset({"except", "excluding", "non"})
# A dash between the name of an owner and the name of its part.
_OWNER_AND_PART: Final = re.compile(r"\s[-\N{EN DASH}\N{EM DASH}]\s")

_AROUND_NAME: Final = " ,;:/|()[]-\N{EN DASH}\N{EM DASH}"

# Fewest letters of a word cut short, and fewest identifying words in part of a name.
_CUT_WORD_LETTERS: Final = 3
_PART_OF_NAME_WORDS: Final = 3
# Fewest letters of a word in which one and two of them may be wrong.
_ONE_TYPO_LETTERS: Final = 3
_TWO_TYPOS_LETTERS: Final = 5


def _words(text: str) -> list[str]:
    """Split *text* into words without accents.

    Neighbouring single letters are one word, so "U.S.", "U. S." and "U S" are all
    "us". The "s" of "children's" is left out.
    """
    return _with_joined_initials(
        _WORD.findall(_POSSESSIVE.sub("", fold_for_match(text)))
    )


def _with_joined_initials(split: Iterable[str]) -> list[str]:
    words: list[str] = []
    after_initial = False
    for word in split:
        initial = len(word) == 1 and word.isalpha()
        if initial and after_initial:
            words[-1] += word
        else:
            words.append(word)
        after_initial = initial
    return words


def identifying_words(name: str, kinds: Collection[str] = ()) -> set[str]:
    """Return the words of *name* that identify its owner, without those in *kinds*.

    Some names have only common words. All of them count then, as in "E.ON SE", and
    with a single one the legal form counts too, as in "On AG". A last "sur" is the
    Spanish word for south, as in "Sudán del Sur", and no French "on".
    """
    words = _words(_LEGAL_SUFFIX.sub("", name))
    return {
        word
        for place, word in enumerate(words, start=1)
        if word not in kinds
        and (word not in _COMMON_WORDS or (word == "sur" and place == len(words)))
    } or set(words if len(words) > 1 else _words(name))


def _held(typed: list[str], needed: set[str]) -> set[str]:
    """Return the *needed* words that were typed. The last one may be cut short."""
    held = needed.intersection(typed)
    if len(typed) > 1 and len(typed[-1]) >= _CUT_WORD_LETTERS:
        held.update(word for word in needed if word.startswith(typed[-1]))
    return held


def identifies_owner(
    text: str,
    name: str,
    *,
    kinds: Collection[str] = (),
    in_full: bool = False,
    with_gaps: bool = False,
) -> bool:
    """Tell whether *text*, which consists of words of *name*, identifies its owner.

    It does when the words it leaves out identify nothing: function words, legal
    forms, "group" and "countries". "Canon" identifies Canon Inc. It also does with at
    least three identifying words of the name and at least half of them. "Croatian
    Civil Aviation" identifies the Croatian Civil Aviation Agency, and "Aviation" does
    not. With *in_full*, every identifying word is needed, and none may be cut short.

    None of the missing identifying words may be a direction, because "Asian Development
    Fund" is not the South Asian Development Fund. Unless *with_gaps* is true, they may
    be only at the start or end of the name, and may not limit it: "East Asia and
    Pacific" is not "East Asia and Pacific (excluding high income)". A word may not occur
    more often than in the name, because "Sudan, South Sudan" names two countries.

    The last word of *text* may be cut short, as in "European Uni". *kinds* are more
    words that identify nothing, in lower case and without accents.
    """
    needed = identifying_words(name, kinds)
    typed, stored = _words(text), _words(name)
    if any(typed.count(word) > stored.count(word) for word in needed & {*typed}):
        return False
    if in_full:
        return bool(needed) and needed.issubset(typed)
    held = _held(typed, needed)
    if held == needed:
        return bool(needed)
    return (
        len(held) >= _PART_OF_NAME_WORDS
        and 2 * len(held) >= len(needed)
        and _DIRECTIONS.keys().isdisjoint(needed - held)
        and (with_gaps or _LIMITS.isdisjoint(needed - held))
        and (with_gaps or _are_neighbours(held, [w for w in stored if w in needed]))
    )


def names_only_the_owner(text: str, name: str) -> bool:
    """Tell whether *name* is that of a body behind its owner, and *text* the owner.

    "European Molecular Biology Laboratory" is not "European Molecular Biology Laboratory
    - European Bioinformatics Institute". What follows the dash is a body if it has a
    word such as "institute". Initials after a dash are the owner itself.
    """
    owner, *parts = _OWNER_AND_PART.split(name, maxsplit=1)
    if not parts or are_initials(parts[0], owner):
        return False
    part = {*_words(parts[0])}
    return not part.isdisjoint(_KINDS) and part.isdisjoint(
        {*_words(text)} - {*_words(owner)}
    )


def identifies_each_time(
    text: str,
    identifies: Callable[[str], bool],
    *,
    is_shared: Callable[[str], bool] = lambda _: False,
) -> bool:
    """Tell whether *text* identifies an owner, or consists of texts that all do.

    "The Gambia, Gambia" and "Germany, Federal Republic of Germany" give one country
    twice. "Sudan, South Sudan" gives two, because "Sudan" does not identify South Sudan.
    So does "Congo, DR Congo", because *is_shared* tells that "Congo" has other owners.
    """
    if identifies(text):
        return True
    if len({*_words(text)}) == len(_words(text)):
        return False
    words = text.split()
    ends = {0}  # The places up to which the words are such texts.
    for end in range(1, len(words) + 1):
        for start in ends:
            part = " ".join(words[start:end]).strip(_AROUND_NAME)
            name = " ".join(dropwhile(_ALL_FUNCTION_WORDS.__contains__, part.split()))
            if name and identifies(part) and not is_shared(name):
                ends.add(end)
                break
    return len(words) in ends


def _are_neighbours(held: set[str], stored: list[str]) -> bool:
    """Tell whether *stored* has every *held* word in one unbroken run."""
    return any(
        is_held and held.issubset(run)
        for is_held, run in groupby(stored, held.__contains__)
    )


def _number(text: str) -> float:
    """Read the digits or the Roman numeral of ``_NUMBER``."""
    if text[-1].isdecimal():
        comma = "" if re.fullmatch(_THOUSANDS, text) else "."
        digits = text.replace(",", comma)
        return float(digits) if "." in digits else int(digits)
    letters = [_ROMAN_DIGITS[char] for char in text.lower()]
    following = [*letters[1:], 0]
    return sum(
        -value if value < after else value
        for value, after in zip(letters, following, strict=True)
    )


def number_in_digits(word: str) -> str | None:
    """Return a word that is a number in digits: "4" for "IV". Otherwise None."""
    if word.isalpha() and word.strip("ivxIVX"):
        return None
    return f"{_number(word):g}" if _NUMBER.fullmatch(word) else None


def _in_other_numeral(text: str) -> str:
    """Return a number in digits as a Roman numeral, and the other way round."""
    value = _number(text)
    if not text[-1].isdecimal():
        return str(value)
    if not text.isdecimal() or not 1 <= value <= _HIGHEST_ROMAN:
        return text
    tens, ones = divmod(int(value), 10)
    return "X" * tens + _ROMAN_ONES[ones]


def in_other_numerals(text: str) -> list[str]:
    """Return *text* with some or all of its numbers in the other numerals.

    "Phase 2 Block 4" gives "Phase II Block 4", "Phase 2 Block IV" and "Phase II Block
    IV". The "1" of "A1" and a number that begins the text stay, and so does a text with
    more than two numbers.
    """
    numbers = [
        found
        for found in _NUMBER.finditer(text)
        if found.start()
        and not text[found.start() - 1].isalnum()
        and not text[found.end() :][:1].isalnum()
    ]
    if len(numbers) > _MOST_REWRITTEN:
        return []
    ends = [0, *(number.end() for number in numbers)]
    choices = [
        [text[end : number.start()] + form for form in (number[0], other)]
        for end, number in zip(ends, numbers, strict=False)
        for other in [_in_other_numeral(number[0])]
    ]
    return ["".join((*parts, text[ends[-1] :])) for parts in product(*choices)][1:]


def is_legal_form(word: str) -> bool:
    """Tell whether *word* is the legal form of a company, such as "Inc."."""
    return word.strip(" .").casefold() in _LEGAL_FORMS


def _numbers(text: str) -> Counter[float]:
    return Counter(map(_number, _NUMBER.findall(text)))


def count_missing_numbers(text: str, name: str) -> int:
    """Return how many numbers of *text* are not in *name*, such as the 4 of "Ward 4"."""
    return (_numbers(text) - _numbers(name)).total()


def _directions(words: Iterable[str]) -> Counter[str]:
    return Counter(point for word in words for point in _DIRECTIONS.get(word, ()))


def _with_points(text: str) -> str:
    return _POINT_LETTER.sub(lambda letter: _POINT_LETTERS[letter[0].lower()], text)


def has_number_or_direction(text: str) -> bool:
    """Tell whether *text* holds a number or a point of the compass."""
    return _NUMBER.search(text) is not None or bool(
        _directions(_words(_with_points(text)))
    )


def replaced_part(
    text: str, names: Collection[str]
) -> Literal["number", "direction"] | None:
    """Tell whether the closest of *names* has another number or direction than *text*.

    The result is "number" for "Ward 4 Clinic" and "Ward 3 Clinic", and "direction" for
    "North Yemen" and "South Yemen". A name without numbers replaces none. The number
    typed may be a slip or a footnote, as in "Germany 1". A direction is replaced when
    each of the two has one that the other lacks, but "est" may be "West" cut short.
    Among names that are equally close, one is enough.
    """
    if not names:
        return None
    text, names = _with_points(text), {*map(_with_points, names)}
    closeness = {name: fuzz.ratio(text, name) for name in names}
    closest = max(closeness.values())
    nearest = [name for name in names if closeness[name] == closest]
    typed = _numbers(text)
    if any(held and typed - held for held in map(_numbers, nearest)):
        return "number"
    words = _words(text)
    for stored in map(_words, nearest):
        pointed = _directions(w for w in words if w != "est" or "west" not in stored)
        held = _directions(stored)
        if held - pointed and pointed - held:
            return "direction"
    return None


def with_capital_letters(normalized: str, raw: str) -> str:
    """Return *normalized* with capitals for the one-letter words that are labels.

    "vitamin D fund" for "Vitamin D Fund". :func:`other_word` and
    :func:`as_written_in` do not read a capital letter as "and".
    """
    if raw == raw.upper():
        labels = _LABELS_IN_CAPITALS
    else:
        labels = {word.casefold() for word in _WORD.findall(raw) if _is_capital(word)}
        # str.title() writes the Spanish "and" as "Y".
        labels.discard("y")
    if not labels:
        return normalized
    return _WORD.sub(
        lambda word: word[0].upper() if word[0] in labels else word[0], normalized
    )


def _is_capital(word: str) -> bool:
    return len(word) == 1 and word.isupper()


# Several checks of one correction ask about the same pairs.
@lru_cache(maxsize=1024)
def other_word(
    text: str, name: str, *, may_cut: bool = False
) -> Literal["added", "replaced"] | None:
    """Tell whether *text* has a word that is no word of *name*.

    The result is "added" when *name* has no word left that it could stand for, as in
    "Kibera Girls School" for "Kibera School". It is "replaced" for "KBC Development
    Bank" and "KfW Development Bank".

    Each word of *name* counts once. A misspelt word is the same word, and so are two
    words written as one and the first letters of a word at the end of *text*. A
    single letter is misspelt only if it stands for a function word. "Y", "e" and "i"
    stand for a longer "and" in *name*, and a first "s" for a first "saint". Between two
    words, "and" in many other languages does too, as in "Bosnia dan Herzegovina". A known
    abbreviation is the same word, and so is the beginning of a word with a full stop, on
    either side: "Gen." and "General". With *may_cut*, the first three or more letters
    of a word in *name* are that word without a full stop too. Words that identify
    nothing do not count, and numbers are left to :func:`replaced_part`, except for one
    letter after a number: "6B" is not "6A", but "1o" is "1º". In Chinese characters,
    a point of the compass at the start is a word.
    """
    point, held = (_DIRECTION_CHARACTERS.get(value[:1]) for value in (text, name))
    if point != held:
        return "replaced" if held else "added"
    labels = {word.casefold() for word in _WORD.findall(text) if _is_capital(word)}
    typed, stored = (
        _AND_SIGN.sub("and", without_accents(value)).translate(_ORDINAL_SIGNS)
        for value in (text, name)
    )
    typed = _ELISION.sub("", typed)
    elided = {found[0][0] for found in _ELISION.finditer(stored)}
    find = partial(_other_word, labels=labels, elided=elided, may_cut=may_cut)
    found = find(typed, stored)
    if found is None or not (_HYPHEN.search(typed) or _HYPHEN.search(stored)):
        return found
    # "Ko-operation" is one misspelt word.
    typed, stored = _HYPHEN.sub("", typed), _HYPHEN.sub("", stored)
    return found if find(typed, stored) else None


def _other_word(
    text: str,
    name: str,
    *,
    labels: Collection[str],
    elided: Collection[str],
    may_cut: bool,
) -> Literal["added", "replaced"] | None:
    typed, stored = _spelled_words(text), _spelled_words(name)
    if "".join(typed) == "".join(stored):
        return None  # "theU.K." only divides the words elsewhere.
    cut = frozenset(_CUT_WORD.findall(f"{text} {name}"))
    free = dict(enumerate(stored))
    rest: dict[int, str] = {}
    for place, word in enumerate(typed):
        same = next((at for at, other in free.items() if other == word), None)
        if same is None:
            rest[place] = word
        else:
            del free[same]
    for place in [*rest]:
        if place in rest and place + 1 in rest:
            pair = rest[place] + rest[place + 1]
            same = next((at for at, other in _choices(free) if other == pair), None)
            if same is not None:
                for at in same:
                    del free[at]
                del rest[place], rest[place + 1]
    others = letters_or_numerals = 0
    for place, word in rest.items():
        if word not in labels and (
            word in _CONJUNCTIONS
            or (word in _FOREIGN_CONJUNCTIONS and 0 < place < len(typed) - 1)
        ):
            # "I" and "E" can both be labels, as in "Block I".
            conjunction = next(
                (
                    at
                    for at, other in free.items()
                    if other in _CONJUNCTIONS and len(word) + len(other) > 2
                ),
                None,
            )
            if conjunction is not None:
                del free[conjunction]
                letters_or_numerals += len(word) == 1
                continue
        if place == 0 and word == "s" and free.get(0) in SAINT_WORDS:
            del free[0]
            continue
        short_for = next(
            (at for at, other in free.items() if _is_short(word, other, cut)), None
        )
        if short_for is not None:
            del free[short_for]
            continue
        if _NUMBER.search(word):
            letters_or_numerals += word.isalpha()
            # "Unit 6B" is not "Unit 6A".
            others += _NUMBER_AND_LETTER.fullmatch(word) is not None and any(
                _NUMBER_AND_LETTER.fullmatch(other) and other[:-1] == word[:-1]
                for other in free.values()
            )
            continue
        if word in _NEVER_IDENTIFY and len(word) > 1:
            continue
        is_last = place == len(typed) - 1
        wrong = {
            at: letters
            for at, other in _choices(free)
            if (
                letters := _wrong_letters(
                    word, other, may_cut=is_last or (may_cut and len(at) == 1)
                )
            )
            is not None
        }
        if not wrong:
            others += 1
            continue
        for at in min(wrong, key=wrong.__getitem__):
            del free[at]
    # "Block V" may be "Block 5", and is not "Block C". "E" is not "A and B".
    if any(
        len(word) == 1 and word.isalpha() and word not in elided
        for word in free.values()
    ):
        others += letters_or_numerals
    if not others:
        return None
    unused = sum(
        word not in elided if len(word) == 1 else word not in _NEVER_IDENTIFY
        for word in free.values()
    )
    return "added" if others > unused else "replaced"


def as_written_in(text: str, name: str) -> str:
    """Return *text* with the abbreviations and the "and" that *name* has.

    "Saint Mary" is "St Mary" for the name "St Mary Hospital", and the reverse. "Dan"
    is "and" for "Bosnia and Herzegovina".
    """
    stored = _spelled_words(without_accents(name))
    conjunction = next((word for word in stored if word in _CONJUNCTIONS), None)
    conjunctions = _CONJUNCTIONS | _FOREIGN_CONJUNCTIONS

    def written(word: re.Match[str]) -> str:
        if (
            conjunction is not None
            and not _is_capital(word[0])
            and without_accents(word[0]) in conjunctions
            and word.start() > 0
            and _WORD.search(text, word.end())
        ):
            return conjunction
        return next(
            (other for other in stored if _is_known_short(word[0], other)), word[0]
        )

    return _WORD.sub(written, text)


def _is_known_short(typed: str, stored: str) -> bool:
    return (typed, stored) in _SHORT_WORDS or (stored, typed) in _SHORT_WORDS


def _is_short(typed: str, stored: str, cut: Collection[str]) -> bool:
    """Tell whether one word is short for the other, as "Is" or "Gen." is.

    *cut* holds the words with a full stop.
    """
    short, word = sorted((typed, stored), key=len)
    return _is_known_short(short, word) or (short in cut and word.startswith(short))


def _choices(words: Mapping[int, str]) -> list[tuple[tuple[int, ...], str]]:
    """Return each word with its place, and each two neighbours written as one."""
    pairs = [
        ((at, at + 1), word + words[at + 1])
        for at, word in words.items()
        if at + 1 in words
    ]
    return [*(((at,), word) for at, word in words.items()), *pairs]


def _spelled_words(text: str) -> list[str]:
    """Split *text* like :func:`_words`, and keep the vowel signs of other scripts."""
    text = _POSSESSIVE.sub("", text)
    if text.isascii():
        return _with_joined_initials(_WORD.findall(text))
    in_word = groupby(text, lambda c: c.isalnum() or unicodedata.category(c)[0] == "M")
    return _with_joined_initials("".join(part) for is_word, part in in_word if is_word)


def _without_marks(word: str) -> str:
    if word.isascii():
        return word
    return "".join(char for char in word if unicodedata.category(char)[0] != "M")


def are_initials(text: str, name: str) -> bool:
    """Tell whether *text* is the initials of *name*, as "CE" of "Commission européenne".

    A function word may give a letter or none: "BAD" is short for "Banque africaine de
    développement".
    """
    words = _words(name)
    letters = "".join(char for char in fold_for_match(text) if char.isalnum())
    initials = "".join(
        f"{word[0]}?" if word in _ALL_FUNCTION_WORDS else word[0] for word in words
    )
    return len(letters) > 1 and re.fullmatch(initials, letters) is not None


def _wrong_letters(typed: str, stored: str, *, may_cut: bool) -> int | None:
    """Count the wrong letters of *typed*, or return None if it is another word.

    Vowel signs count for the length of a word and are never wrong letters.
    """
    if min(len(typed), len(stored)) < 2:
        # Only a function word may be cut to a letter, as in "Bank o Kenya".
        is_cut = stored in _COMMON_WORDS and len(stored) == 2 and typed in stored
        return 1 if is_cut else None
    if may_cut and len(typed) >= _CUT_WORD_LETTERS and stored.startswith(typed):
        return 0
    letters = max(len(typed), len(stored))
    # "Republic fo Kenya" has a misspelt "of", and "RD Congo" the letters of "DR Congo".
    is_short_slip = stored in _COMMON_WORDS or typed == stored[::-1]
    allowed = (letters >= _ONE_TYPO_LETTERS or is_short_slip) + (
        letters >= _TWO_TYPOS_LETTERS
    )
    wrong = OSA.distance(_without_marks(typed), _without_marks(stored))
    return wrong if wrong <= allowed else None


def has_every_word(text: str, name: str) -> bool:
    """Tell whether *text* has all the words of *name* that identify its owner."""
    needed = identifying_words(name)
    return bool(needed) and _held(_words(text), needed) == needed


def is_part_of_name(text: str, name: str) -> bool:
    """Tell whether *name* has every word of *text*, as often as *text* has it."""
    return Counter(_words(text)) <= Counter(_words(name))


def is_shortened_name(text: str, name: str) -> bool:
    """Tell whether *text* is *name* but for words of which it has the beginning.

    "Univ of Nairobi" is "University of Nairobi". At least three letters are left.
    """
    typed, stored = _words(text), _words(name)
    return len(typed) == len(stored) and all(
        word == whole or (len(word) >= _CUT_WORD_LETTERS and whole.startswith(word))
        for word, whole in zip(typed, stored, strict=True)
    )


def has_same_words(text: str, name: str) -> bool:
    """Tell whether *text* has the words of *name* in any order.

    "Lucia, St." has those of "Saint Lucia". Accents and "and" do not count.
    """
    typed, stored = (
        Counter(
            SHORT_FORMS.get(word, word)
            for word in _words(without_accents(value))
            if word != "and"
        )
        for value in (text, name)
    )
    return typed == stored


def is_whole_name(text: str, name: str) -> bool:
    """Tell whether *text* is *name* but for its "The", legal form and "Group".

    "Apple" is the whole name of Apple Inc., and "Write" is not that of "Write In".
    """
    typed, stored = (
        [w for w in _words(value) if w != "the" and w not in _GROUP_WORDS]
        for value in (text, _LEGAL_SUFFIX.sub("", name))
    )
    return typed == stored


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


def ends_in_name(text: str, name: str) -> bool:
    """Tell whether the last word of *text* is an identifying word of *name*."""
    return not identifying_words(name).isdisjoint(_words(text)[-1:])


def adds_legal_form(text: str, name: str) -> bool:
    """Tell whether *text* ends in a legal form and *name* does not.

    "Canon Ltd" adds one to "Canon", and "Danone Ltd" none to "Danone SAS".
    """
    return bool(legal_forms(text)) and not legal_forms(name)


def legal_forms(name: str) -> set[str]:
    """Return the legal forms in *name*, at its end and beside a bracket.

    "S.A.", "SA" and "Société Anonyme" all give "sa".
    """
    return {_abbreviated(found[0]) for found in _LEGAL_SUFFIX.finditer(name)}


def _abbreviated(form: str) -> str:
    text = " ".join(_words(form))
    for in_full, short in _FORMS_WITHOUT_ACCENTS.items():
        text = text.replace(in_full, short)
    return text


def may_share_legal_form(text: str, name: str) -> bool:
    """Tell whether the legal form of *text* may stand for that of *name*.

    "Ltd" may stand for "Inc", because both are of companies with an English name, and
    "KGaA" may not, because that is another company. A text or name without a form may
    have any.
    """
    typed, stored = map(_legal_languages, (text, name))
    return not typed or not stored or not typed.isdisjoint(stored)


def _legal_languages(name: str) -> frozenset[str]:
    """Return the languages of the legal forms of *name*, or none without a form.

    "AG & Co. KGaA" is German. Forms with no language in common have those of each.
    """
    languages = [
        _LANGUAGES_OF_FORM[word]
        for form in legal_forms(name)
        for word in form.split()
        if word in _LANGUAGES_OF_FORM
    ]
    if not languages:
        return frozenset()
    return frozenset.intersection(*languages) or frozenset.union(*languages)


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
    "ABBREVIATIONS",
    "REGION_CODES",
    "SAINT_WORDS",
    "SHORT_FORMS",
    "adds_legal_form",
    "are_initials",
    "as_written_in",
    "count_missing_numbers",
    "ends_in_name",
    "has_every_word",
    "has_number_or_direction",
    "has_same_words",
    "identifies_owner",
    "identifying_words",
    "in_other_numerals",
    "is_legal_form",
    "is_part_of_name",
    "is_shortened_name",
    "is_whole_name",
    "legal_forms",
    "may_share_legal_form",
    "names_only_the_owner",
    "number_in_digits",
    "other_word",
    "replaced_part",
    "starts_name",
    "with_capital_letters",
    "without_end_bracket",
    "without_legal_form",
]
