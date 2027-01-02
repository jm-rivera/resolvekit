"""Decide which record a text names.

Each difference between a text and a name has a price, paid in letters that agree.
The prices are in ``data/prices.json``.
"""

from __future__ import annotations

import heapq
import itertools
import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Set
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from functools import cache, cached_property
from operator import itemgetter
from typing import Final, NamedTuple

from rapidfuzz.distance import OSA

from resolvekit._core.linking.exact_code import check_deadline
from resolvekit._core.matching.catalogue import CITY_TYPE, Catalogue, TypeRules
from resolvekit._core.matching.index import (
    CLASS_OF_TYPE,
    COUNTRY_TYPE,
    NATIONAL_TYPES,
    NameKind,
)
from resolvekit._core.matching.spelling import (
    bits_as_a_name,
    bits_as_a_slip,
    is_known_name,
    is_town_word,
)
from resolvekit._core.matching.words import (
    BRACKET,
    CLASSES,
    COMMON_SPELLINGS,
    FUNCTION_WORDS,
    KINDS,
    LEGAL_FAMILY,
    LIGHT_WORDS,
    LIMITS,
    accents,
    beginning,
    content,
    has_han,
    is_direction,
    is_initials_of,
    labels,
    load_data,
    run_together,
    similar_spellings,
    spaced_numbers,
    split_words,
    standard_form,
    tells_apart,
)
from resolvekit._core.util.name_forms import (
    code_beside,
    name_and_short_name,
    without_closing_marks,
    without_end_stop,
)
from resolvekit._core.util.name_words import number_in_digits
from resolvekit._core.util.normalization import without_accents

_PRICES: Final[dict[str, float]] = load_data("prices.json")
_KNOWLEDGE: Final = load_data("knowledge.json")
_MISSPELLINGS: Final = frozenset(_KNOWLEDGE["misspellings"])
_NATIONAL_CLASSES: Final = frozenset(
    CLASS_OF_TYPE.get(name, "other") for name in NATIONAL_TYPES
)
_MAX_AREA_WORDS: Final = 6
_CONJUNCTIONS: Final = frozenset({"and", "&", "et", "y", "e", "und", "og", "ja"})
_MAX_LEADING_COUNTRY: Final = 3
_MAX_MISSPELT: Final = 3
_MAX_CORRECTIONS: Final = 64
# Small words that can also begin the word that tells two countries apart.
_STARTS_OF_KINDS: Final = frozenset(
    word
    for word in FUNCTION_WORDS
    if any(kind.startswith(word) for kind in ("democratic", "arab"))
)
_SHORT: Final = 5
_OTHER_WORDS: Final = 4  # the likeness of a name that is not written like the text
_SHORTEST_START: Final = 3  # letters of a word that is cut off
_MANY_NAMES: Final = 2000  # a word of so many names is skipped if another is rarer
_MAX_NEAR_ROWS: Final = 30
_MAX_NEAR: Final = 10
# Words that stand before the rest of a name, so that none ends with one.
_LINKS: Final = ("of", "de", "du", "des")
_FORMS: Final = LIGHT_WORDS["country"] - FUNCTION_WORDS
# What a country calls itself. "Islands" only describes it: "Fiji Islands".
_FORMS_OF_STATE: Final = _FORMS - {"islands", "ilhas", "islas", "iles", "inseln"}
_NO_SPACE: Final = re.compile(r"(?<=[^\W\d_A-Z])(?=[A-Z][a-z])")
_DIGIT: Final = re.compile(r"\d")
_POSTCODE: Final = re.compile(r"(?<=\w)[\s,]+\d{4,6}(?:-\d{4})?\s*$")
_POSSESSIVE_END: Final = re.compile(r"(?<=\w\w)['’]s$")  # noqa: RUF001 - an apostrophe
_BREAK: Final = re.compile(r"[,()]")
# What a name adds about itself, as in "FSD Africa (FSDA)".
_DESCRIPTION: Final = re.compile(r"\s*[(\[]")
_DASH: Final = re.compile(r"\s[-–—]\s")  # noqa: RUF001 - a dash
# A dot or a line below, and the Maltese "ħ". Latvian names have the macron.
_ROMANIZED: Final = frozenset("\u0323\u0331ħ")
_HANGING: Final = re.compile(r"\w\s+[-–—]\s*$")  # noqa: RUF001 - a dash
_INITIALS_IN_BRACKETS: Final = re.compile(r"\(([A-Z]{3,})\)")
_POINTED: Final = re.compile(r"(?:[^\W\d_]\.\s?){2,}")  # "e.u."
_MARK: Final = re.compile(r"[^\w\s.,;:&'’`()\[\]-]")  # noqa: RUF001 - an apostrophe


class Refusal(Enum):
    """Why a name that resembles the text is not what it names."""

    OUT_OF_SCOPE = auto()  # the call rules the record out
    OTHER_AREA = auto()
    OTHER_NAME_IN_BRACKETS = auto()
    NEEDS_COUNTRY = auto()
    NAME_OF_ITS_OWN = auto()  # the misspelt word can be a name that nobody listed
    TOO_DIFFERENT = auto()
    OTHER_NUMBER = auto()
    OTHER_DIRECTION = auto()
    OTHER_WORDS = auto()  # the text and the name share only some words


class Correction(NamedTuple):
    typed: str
    meant: str
    distance: int


@dataclass(frozen=True, slots=True)
class Match:
    """A record that the text may name, and what the text differs in."""

    record: int
    pack_id: str
    entity_id: str
    name: str  # in its standard form
    stored: str  # the name as the data have it, or the code as typed
    price: float = 0.0
    agree: float = 0.0
    unlike: int = 0  # the letters that differ, to order names that do not match
    notes: tuple[str, ...] = ()
    corrections: tuple[Correction, ...] = ()
    refusal: Refusal | None = None
    with_area: bool = False
    is_exact: bool = False  # the text has the words of the name, and no others
    stops_early: bool = False
    lacks_accents: bool = False  # or has others
    lacks_country: bool = False  # the name begins with a country that is not said
    is_partial: bool = False  # the name has more words
    is_own: bool = False  # the caller gave the record this name
    is_shortened: bool = False  # the name is a part of a longer one of the record
    is_main: bool = False  # this is the canonical name
    country_named: str | None = None  # a body whose whole name is that of its country
    is_fixed: bool = False  # the name stays with this record, not with its successor
    code_system: str | None = None
    is_coded: bool = False  # the text has a code of the record beside the name
    unsaid: frozenset[str] = frozenset()  # the name of a country lacks these forms
    accounts: bool = False  # only misspelt words differ


@dataclass(frozen=True, slots=True)
class CodeHit:
    """A record that has the text as a code."""

    pack_id: str
    entity_id: str
    system: str
    behind_article: bool = False


@dataclass(frozen=True, slots=True)
class Scope:
    """What a call searches.

    Attributes:
        packs: The packs whose records can match.
        country: The ISO code of the country that the call gives.
        countries: Those of every country that it names, also as a parent.
        parents: The IDs of the records that the one meant is a part of.
        exists: Keeps the records that the call searches at all.
        coded: The pack and ID of each record that has the word beside the name as a
            code, as Sudan has "SUD" in "Sudan (SUD)".
        admits: Keeps the records that the filters of the call accept.
        successor: Gives the record that followed another by the date of the call.
        corrects: Whether misspelt names match.
        completes: Whether the start of a name matches.
        folds: Whether a name matches without its accents.
        exact_only: Whether a name must have the words of the text, and no others.
        any_case: Whether the text "eu" can be the abbreviation "EU". It is no name without
            this, and "(eu)" and "eu, France" are none with it.
        deadline: The monotonic time at which the search stops.
    """

    packs: frozenset[str]
    country: str | None = None
    countries: frozenset[str] = frozenset()
    parents: frozenset[str] = frozenset()
    exists: Callable[[str, list[str]], Iterable[str]] | None = None
    admits: Callable[[str, list[str]], Iterable[str]] | None = None
    successor: Callable[[str, str], str] | None = None
    corrects: bool = True
    completes: bool = True
    folds: bool = True
    exact_only: bool = False
    any_case: bool = False
    coded: frozenset[tuple[str, str]] = frozenset()
    deadline: float | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    """What the text names.

    Attributes:
        matches: The one record, or those that fit equally.
        near: The closest records, when none fits.
        needs_country: Whether the matches share a name that needs its country.
        outranked: The records that have the same name and a less likely type.
    """

    matches: tuple[Match, ...] = ()
    near: tuple[Match, ...] = ()
    needs_country: bool = False
    outranked: tuple[Match, ...] = ()


@dataclass(frozen=True, slots=True)
class _Reading:
    """One way to read the text.

    The words are the name, each set of areas must hold the record, and the words of
    a bracket must be another name of it. A cut word is written out among the words, and
    a mark at the end is not among them.
    """

    words: list[str]
    areas: list[frozenset[int]] = field(default_factory=list)
    also: list[str] = field(default_factory=list)
    unmarked: bool = False  # nothing in the text says that *also* is a second name
    cut_first: bool = False  # the text has the first letter of the first word
    corrections: tuple[Correction, ...] = ()
    was_known: bool = False  # the corrected word is in the catalogue as it is
    price: float = 0.0  # of a word of the text that is left out
    cut: tuple[str, str] | None = None  # a word of which one side has only the start
    note: str = ""  # a mark after the name, such as "(1)"


class _Hit(NamedTuple):
    row: int
    class_: str
    missing: list[str]
    completed: str = ""


def load_other_meanings() -> dict[str, list[str]]:
    """Return the texts that name something else than the record they resemble."""
    return load_data("other_meanings.json")["texts"]


@cache
def _read_facts() -> dict[str, frozenset[tuple[str, str]]]:
    """Return what is listed of each text: the kind of fact, and its country."""
    facts: defaultdict[str, set[tuple[str, str]]] = defaultdict(set)

    def add(kind: str, texts: Iterable[str], country: str = "") -> None:
        for text in texts:
            facts[" ".join(split_words(text))].add((kind, country))

    for kind, texts in load_other_meanings().items():
        add(f"other_meaning/{kind}", texts)
    national = load_data("national_names.json")
    for kind in ("identifies", "needs_country"):
        for country, texts in national[kind].items():
            add(kind, texts, country)
    optional = load_data("optional_phrases.json")
    add("before_country", optional["phrases"])
    for one in optional["exceptions"]:
        add("never_behind_phrase", one["names"])
    add("ambiguous_word", _KNOWLEDGE["ambiguous_words"])
    add("ambiguous_code", _KNOWLEDGE["ambiguous_codes"])
    return {text: frozenset(kinds) for text, kinds in facts.items()}


class NameMatcher:
    """Finds the record that a text names in a catalogue."""

    def __init__(self, catalogue: Catalogue) -> None:
        self._catalogue = catalogue
        self._facts = _read_facts()
        self._own_names: dict[int, bool] = {}

    @cached_property
    def _shared_names(self) -> frozenset[int]:
        """Return the national bodies with a name that other countries give theirs."""
        catalogue = self._catalogue
        return frozenset(
            record
            for text, kinds in self._facts.items()
            for kind, country in kinds
            if kind == "needs_country"
            for row, _ in catalogue.bag(text.split(), _NATIONAL_CLASSES)
            for record in (catalogue.owner(row)[0],)
            if catalogue.home(record) == country and catalogue.rules(record).national
        )

    def _has_full_name_of_its_own(self, record: int) -> bool:
        """Whether a full name of a national body identifies it, or it has none."""
        if (known := self._own_names.get(record)) is None:
            full = [
                words
                for name in self._catalogue.names_of(record)
                if len(words := split_words(name)) > 1
            ]
            known = self._own_names[record] = not full or any(
                self._identifies(words, record, "", is_whole=True) for words in full
            )
        return known

    def _is_short_for_shared(self, initials: str, record: int) -> bool:
        """Whether *initials* stand for a name that needs its country.

        "EPA" is "Environmental Protection Agency", which Ghana has too, and "DOL" is
        "Department of Labor". "USDA" has the country among its letters.
        """
        return any(
            initials
            in (
                "".join(word[0] for word in words),
                "".join(word[0] for word in words if word not in FUNCTION_WORDS),
            )
            and not self._identifies(words, record, "", is_whole=True, elsewhere=True)
            for words in map(split_words, self._catalogue.names_of(record))
            if len(words) > 1
        )

    def find(self, text: str, scope: Scope, codes: Iterable[CodeHit] = ()) -> Decision:
        """Decide what *text* names among the records of *scope*."""
        named = self._by_code(codes, text)
        typed, text = text, standard_form(text)
        words = split_words(text)
        if not words:
            return Decision()
        readings = list(self._readings(text, words))
        if scope.any_case and len(_written_content(text)) <= _SHORT:
            # "Gap" is the company of that name before it is the abbreviation "GAP".
            as_written = replace(scope, any_case=False)
            tried = (
                (reading, hit) for reading in readings for hit in self._whole(reading)
            )
            whole = self._compare(tried, text, as_written)
            if self._choose(whole, text, as_written, typed=typed):
                scope = as_written
        repaired: list[_Reading] | None = None
        refused: list[Match] = []
        ways: list[tuple[Callable[[_Reading], Iterator[_Hit]], bool]] = [
            (self._whole, False)
        ]
        if scope.corrects:
            ways.append((self._whole, True))
        if scope.completes:
            ways.append((self._begun, False))
            if scope.corrects:
                ways.append((self._begun, True))
        for search, corrected in ways:
            check_deadline(scope.deadline)
            if search == self._whole and corrected:
                # Two whole names side by side are not misspelt as well.
                readings = [reading for reading in readings if not reading.unmarked]
            if corrected:
                if repaired is None:
                    repaired = [c for r in readings for c in self._corrected(r, text)]
                todo = repaired
            else:
                todo = readings
            tried = ((reading, hit) for reading in todo for hit in search(reading))
            found = self._compare(tried, text, scope, named)
            named = []
            if decided := self._choose(found, text, scope, typed=typed):
                if corrected or search != self._whole or not scope.corrects:
                    return decided
                return self._misspelt(readings, decided, text, scope) or decided
            refused += found
            if search != self._whole:
                continue
            if corrected:
                tried = (
                    pair for reading in readings for pair in self._one_off(reading)
                )
                found = self._compare(tried, text, scope)
                if decided := self._choose(found, text, scope, typed=typed):
                    return decided
                refused += found
            elif any(map(_is_settled, found)) or (
                not scope.countries and self._has_other_meaning(words)
            ):
                break
        return self._refuse(text, words, scope, refused)

    def rank(
        self, text: str, scope: Scope, codes: Iterable[CodeHit] = (), *, most: int
    ) -> tuple[Match, ...]:
        """Return the records closest to *text*, whether or not it names one."""
        decision = self.find(text, scope, codes)
        text = standard_form(text)
        found = [*decision.matches, *decision.near]
        if len(found) < most:
            check_deadline(scope.deadline)
            found += self._nearest(text, split_words(text), scope, most=most)
        return _one_each(found)[:most]

    def owners(
        self, text: str, scope: Scope, codes: Iterable[CodeHit] = ()
    ) -> tuple[Match, ...]:
        """Return every record that has *text* as its name or code.

        A pack where it is a code gives no names. The filters of the call are only
        noted, as a refusal.
        """
        named = self._by_code(codes, text)
        text = standard_form(text)
        words = split_words(text)
        if not words:
            return ()
        reading = _Reading(words)
        tried = ((reading, hit) for hit in self._whole(reading))
        coded = {match.pack_id for match in named}
        allowed = (None, Refusal.NEEDS_COUNTRY, Refusal.OUT_OF_SCOPE)
        return _one_each(
            [
                match
                for match in self._compare(tried, text, scope, named)
                if match.code_system is not None
                or (
                    match.is_exact
                    and not match.lacks_accents
                    and match.refusal in allowed
                    and match.pack_id not in coded
                )
            ]
        )

    def country_of_body(self, pack_id: str, entity_id: str) -> str | None:
        """Return the ISO code of the country that a national body belongs to."""
        catalogue = self._catalogue
        for record in catalogue.records(entity_id, pack_id):
            if catalogue.rules(record).national and (home := catalogue.home(record)):
                return home
        return None

    def _by_code(self, codes: Iterable[CodeHit], text: str) -> list[Match]:
        return [
            Match(
                record,
                hit.pack_id,
                hit.entity_id,
                standard_form(text),
                text,
                # "the CAF" can have the code "CAF", and is sooner a name.
                price=_PRICES["type_unsaid"] * hit.behind_article,
                is_exact=True,
                is_own=self._catalogue.has_own(record),
                code_system=hit.system,
            )
            for hit in codes
            for record in self._catalogue.records(hit.entity_id, hit.pack_id)
        ]

    # Reading the text

    def _misspelt(
        self, readings: list[_Reading], decided: Decision, text: str, scope: Scope
    ) -> Decision | None:
        """Return the country whose whole name the text is but for one misspelt word.

        It is likelier than one that has the form of a state behind its name and not in
        it. "Dominica Republic" is the Dominican Republic. "Republic of" can stand before
        any country, so "Republic of Dominica" is Dominica.
        """
        words = split_words(text)
        if _BREAK.search(text) or words[-1] in _LINKS:
            return None  # "Dominica, Republic of" is "Republic of Dominica".
        first = [word for word in words[:2] if word != "the"][:1]
        if not all(
            match.unsaid and split_words(match.name)[:1] == first
            for match in decided.matches
        ):
            return None
        tried = (
            (self._one_word(reading, typed, meant, known=True), hit)
            for reading in readings
            if not reading.areas
            for typed in content(reading.words, "country")
            for meant in self._catalogue.near_words(typed)
            if OSA.distance(typed, meant) == 1 and not tells_apart(typed, meant)
            for hit in self._whole(self._one_word(reading, typed, meant, known=True))
        )
        found = [m for m in self._compare(tried, text, scope) if m.accounts]
        return self._choose(found, text, scope, typed=text)

    def _readings(self, text: str, words: list[str]) -> Iterator[_Reading]:
        yield _Reading(words)
        if (listed := split_words(spaced_numbers(text))) != words:
            yield _Reading(listed)
        for saint in _with_saint(text, words):
            yield _Reading(saint, cut_first=True)
        if len(words) > 2 and words[-1] in _LINKS:
            # "Botswana, Republic of" without its comma: no name ends so.
            for i in range(1, len(words) - 1):
                yield _Reading([*words[i:], *words[:i]])
        for spaced in self._with_spaces(text, words):
            yield _Reading(spaced)
        unmarked = without_closing_marks(text)
        # "CO²" and "m²" are no names with a footnote.
        is_formula = (
            len(unmarked) < 3 and text[-1] in "\N{SUPERSCRIPT TWO}\N{SUPERSCRIPT THREE}"
        )
        if unmarked != text and split_words(unmarked) and not is_formula:
            yield _Reading(split_words(unmarked), note=text[len(unmarked) :])
        if len(words) > 1 and words[-1].isdigit() and len(words[-1]) == 1:
            # The number of a footnote.
            yield _Reading(words[:-1], price=_PRICES["type_unsaid"], note=words[-1])
        if (owner := _POSSESSIVE_END.sub("", text)) != text:
            yield _Reading(split_words(owner), price=_PRICES["type_unsaid"], note="'s")
        if words[1:-1] and (written := _with_digits(words)) != words:
            yield _Reading(written)
        if len(words) > 1 and words[-1] in LEGAL_FAMILY:
            yield _Reading(words[:-1], price=_PRICES["type_unsaid"])
        bracket = BRACKET.search(text)
        if len(words) > 1 and words[-1] not in words[:-1]:
            # "World Trade Organization WTO", "Sudan SUD"
            yield _Reading(words[:-1], also=words[-1:], unmarked=True)
        if parts := name_and_short_name(text):
            yield _Reading(split_words(parts[0]), also=split_words(parts[1]))
        if bracket and not (parts and text.startswith(parts[0])):
            rest = split_words(f"{text[: bracket.start()]} {text[bracket.end() :]}")
            inside = split_words(bracket[1])
            # "Congo (Republic of the Congo)" has one name, the full one.
            if rest and not {*rest} <= {*inside}:
                yield _Reading(rest, also=inside)
        last = words[-1]
        if len(words) > 1 and len(last) > 3 and last not in LEGAL_FAMILY:
            full = [form for form in LEGAL_FAMILY if form.startswith(last)]
            if full:
                yield _Reading([*words[:-1], min(full)])
        place = _POSTCODE.sub("", text)
        placed = split_words(place)
        codes = place.rsplit(maxsplit=1)[-1].isupper() or place.islower()
        # "Victoria County, Victoria" is a county, and not Victoria in County Victoria.
        before_comma = len(split_words(place.partition(",")[0])) if "," in place else 0
        for i in range(max(1, len(placed) - _MAX_AREA_WORDS), len(placed)):
            if _joins(reversed(placed[:i])) or (
                i == before_comma - 1 and placed[i] in LIGHT_WORDS["place"]
            ):
                continue
            # "Universidad de las Américas" has the continent in its name.
            is_linked = placed[i - 1] in FUNCTION_WORDS
            for areas in self._chains(placed[i:], codes):
                if not is_linked or all(map(self._within_country, areas)):
                    yield _Reading(placed[:i], areas)
        for i in range(1, min(_MAX_LEADING_COUNTRY + 1, len(words))):
            countries = frozenset(
                record
                for record in self._catalogue.areas(words[:i])
                if self._catalogue.rules(record).name == COUNTRY_TYPE
            )
            if countries and not _joins(words[i:]):
                yield _Reading(words[i:], [countries])

    def _within_country(self, area: frozenset[int]) -> frozenset[int]:
        """Return the areas that are a country or in one, so no continent."""
        return frozenset(one for one in area if self._catalogue.home(one))

    def _with_spaces(self, text: str, words: list[str]) -> Iterator[list[str]]:
        """Yield the words with a space put back, as in "SaintMartin"."""
        spaced = split_words(_NO_SPACE.sub(" ", text))
        if spaced != words:
            yield spaced
        for i, word in enumerate(words):
            if self._is_known(word):
                continue
            for link in _LINKS:
                rest = word.removesuffix(link)
                if rest != word and len(rest) > 3 and self._is_known(rest):
                    yield [*words[:i], rest, link, *words[i + 1 :]]

    def _chains(self, words: list[str], codes: bool) -> Iterator[list[frozenset[int]]]:
        """Yield the ways to read *words* as an area, or as one in a larger one."""
        if _joins(words) or _joins(reversed(words)):
            return
        for i in range(1, len(words) + 1):
            first = self._catalogue.areas(words[:i], codes=codes)
            if first and i == len(words):
                yield [first]
            elif first:
                for rest in self._chains(words[i:], codes):
                    yield [first, *rest]

    def _is_known(self, word: str) -> bool:
        return (
            word.isdigit()
            or self._is_ordinary(word)
            or self._catalogue.word_use(word).known
        )

    def _is_ordinary(self, word: str) -> bool:
        """Whether the word is listed as having a meaning of its own."""
        return any(
            kind.startswith(("other_meaning", "ambiguous"))
            for kind, _ in self._facts.get(word, ())
        )

    def _said_of(self, words: list[str]) -> frozenset[tuple[str, str]]:
        return self._facts.get(" ".join(words), frozenset())

    def _has_other_meaning(self, words: list[str]) -> bool:
        """Whether the whole text is listed as a word, person or place.

        A catalogue with cities has the places itself.
        """
        kinds = {kind for kind, _ in self._facts.get(" ".join(words), ())}
        if self._catalogue.has_cities:
            kinds.discard("other_meaning/places")
        return any(kind.startswith("other_meaning") for kind in kinds)

    def _corrected(self, reading: _Reading, text: str) -> Iterator[_Reading]:
        """Yield the reading with each unknown word as one of the catalogue."""
        words, alone = reading.words, len(reading.words) == 1
        if not reading.corrections and len(words) > 2:
            for i, link in self._misspelt_links(words, text):
                meant = [*words[:i], link, *words[i + 1 :]]
                fixed = (Correction(words[i], link, 1),)
                one = replace(reading, words=meant, corrections=fixed)
                yield one
                yield from self._corrected(one, text)
        unknown = [
            i
            for i, word in enumerate(words)
            if len(word) > 1 + 2 * (alone and word.isascii())
            and word not in FUNCTION_WORDS
            and not word.isdigit()
            and not has_han(word)
            and not self._is_ordinary(word)
            and (alone or not self._is_known(word))
        ]
        if not 0 < len(unknown) <= _MAX_MISSPELT:
            return
        options = []
        for i in unknown:
            near = sorted(
                (OSA.distance(words[i], word), word)
                for word in self._catalogue.near_words(words[i])
            )
            least = min((distance for distance, _ in near if distance), default=0)
            found = [
                Correction(words[i], word, distance)
                for distance, word in near
                if 0 < distance <= _most_slips(words[i], word)
                and not (alone and distance > least)
                and not tells_apart(words[i], word)
                and word not in FUNCTION_WORDS
                and not word.isdigit()
            ][:8]
            found += [
                Correction(words[i], short, distance)
                for long, short in similar_spellings(words[i])
                if (distance := OSA.distance(words[i], long)) == 1
            ]
            if len(words) > 2:
                found += [
                    Correction(words[i], word, 1)
                    for distance, word in near
                    if distance == 1 and word in FUNCTION_WORDS
                ]
            options.append(found)
        use = self._catalogue.word_use(words[0])
        was_known = alone and use.known and not use.only_added
        for chosen in itertools.islice(itertools.product(*options), _MAX_CORRECTIONS):
            meant = list(words)
            for i, correction in zip(unknown, chosen, strict=True):
                meant[i] = correction.meant
            yield replace(
                reading,
                words=meant,
                corrections=(*reading.corrections, *chosen),
                was_known=was_known,
            )

    @staticmethod
    def _misspelt_links(words: list[str], text: str) -> Iterator[tuple[int, str]]:
        """Yield the short words that can be a misspelt "of" or "for", and where they are.

        A letter in capitals is a label, as in "Plan B".
        """
        written = text.split()
        for i, word in enumerate(words):
            if len(word) < 4 and word not in FUNCTION_WORDS and word in written:
                for link in (*_LINKS, "for"):
                    if OSA.distance(word, link) == 1:
                        yield i, link

    # Finding names

    def _whole(self, reading: _Reading) -> Iterator[_Hit]:
        """Yield the names with the same words, or the same letters run together."""
        run = (run_together(reading.words),)
        rows = dict(self._catalogue.bag(reading.words))
        rows |= self._catalogue.named("run", dict.fromkeys(CLASSES, run))
        for row, class_ in rows.items():
            yield _Hit(row, class_, [])

    def _begun(self, reading: _Reading) -> Iterator[_Hit]:
        """Yield the longer names that begin with the text."""
        bodies = {class_: beginning(reading.words, class_) for class_ in CLASSES}
        shortest: dict[str, dict[int, int]] = {}
        for row, class_ in self._catalogue.named("begins", bodies):
            body = bodies[class_]
            words = beginning(split_words(self._catalogue.name(row)), class_)
            length, rest = len(words), words[len(body) :]
            if len(rest) > 1 and not self._catalogue.is_own(row):
                # A shorter name of another record with these words is closer. "Busia"
                # can mean each of the caller's own records that begin with it.
                if class_ not in shortest:
                    shortest[class_] = self._shortest_with(tuple(body), class_)
                record = self._catalogue.owner(row)[0]
                if any(r != record and n < length for r, n in shortest[class_].items()):
                    continue
            yield _Hit(row, class_, rest)
        cut = {
            class_: body[:-1]
            for class_, body in bodies.items()
            if len(body) > 1 and len(body[-1]) > 2 and not body[-1].isdigit()
        }
        for row, class_ in self._catalogue.named("begins", cut):
            *_, last = bodies[class_]
            theirs = beginning(split_words(self._catalogue.name(row)), class_)
            word, *rest = theirs[len(cut[class_]) :]
            if word != last and word.startswith(last):
                yield _Hit(row, class_, rest, completed=word)

    def _shortest_with(self, body: tuple[str, ...], class_: str) -> dict[int, int]:
        """Return the two records whose names hold *body* in the fewest words."""
        catalogue = self._catalogue
        lengths: dict[int, int] = {}
        for row in set.intersection(*(set(catalogue.rows_with(w)) for w in body)):
            record, length = (
                catalogue.owner(row)[0],
                len(self._content_of(row, class_)),
            )
            lengths[record] = min(length, lengths.get(record, length))
        return dict(heapq.nsmallest(2, lengths.items(), key=itemgetter(1)))

    def _one_off(self, reading: _Reading) -> Iterator[tuple[_Reading, _Hit]]:
        """Yield the names of three words or more that differ by a slip in one."""
        bodies = {class_: sorted(content(reading.words, class_)) for class_ in CLASSES}
        for typed in dict.fromkeys(reading.words):
            if has_han(typed):
                continue
            others = {class_: list(b) for class_, b in bodies.items() if typed in b}
            for rest in others.values():
                rest.remove(typed)
            others = {class_: rest for class_, rest in others.items() if rest}
            known = self._is_known(typed)
            if meant := _function_word_near(typed):
                longer = {class_: r for class_, r in others.items() if len(r) > 1}
                corrected = self._one_word(reading, typed, meant, known)
                for row, class_ in self._catalogue.named("bag", longer):
                    yield corrected, _Hit(row, class_, [])
            for row, class_ in self._catalogue.named("hole", others):
                left = list(self._content_of(row, class_))
                for word in others[class_]:
                    left.remove(word)
                meant = left[0]
                if not known and _is_cut(typed, meant, self._catalogue.name(row)):
                    words = [meant if w == typed else w for w in reading.words]
                    yield (
                        replace(reading, words=words, cut=(typed, meant)),
                        _Hit(row, class_, []),
                    )
                    continue
                distance = OSA.distance(typed, meant)
                if not distance or tells_apart(typed, meant):
                    continue
                if self._catalogue.is_own(row) and self._caller_writes(typed):
                    continue  # the caller writes the word in another name
                if (
                    distance <= _most_slips(typed, meant) - known
                    and len(meant) - distance > 1
                ):
                    corrected = self._one_word(reading, typed, meant, known)
                    yield corrected, _Hit(row, class_, [])

    def _is_in_many_own(self, word: str) -> bool:
        """Whether three or more names of the caller's records have *word*."""
        own = filter(self._catalogue.is_own, self._catalogue.rows_with(word))
        return sum(1 for _ in itertools.islice(own, 3)) > 2

    def _caller_writes(self, word: str) -> bool:
        return any(map(self._catalogue.is_own, self._catalogue.rows_with(word)))

    def _one_word(
        self, reading: _Reading, typed: str, meant: str, known: bool
    ) -> _Reading:
        correction = Correction(typed, meant, OSA.distance(typed, meant))
        return replace(
            reading,
            words=[meant if word == typed else word for word in reading.words],
            corrections=(correction,),
            was_known=known,
        )

    def _content_of(self, row: int, class_: str) -> list[str]:
        return content(split_words(self._catalogue.name(row)), class_)

    # Comparing a text with a name

    def _compare(
        self,
        tried: Iterable[tuple[_Reading, _Hit]],
        text: str,
        scope: Scope,
        named: Iterable[Match] = (),
    ) -> list[Match]:
        """Return the names that resemble the text, with what speaks against each."""
        return self._filter(
            [
                *named,
                *(
                    match
                    for reading, hit in tried
                    if (match := self._price(reading, hit, text, scope)) is not None
                ),
            ],
            scope,
        )

    def _filter(self, found: list[Match], scope: Scope) -> list[Match]:
        """Apply the date and the filters of the call."""
        if scope.successor is not None:
            found = [self._at_date(match, scope.successor) for match in found]
        for keep, drops in ((scope.exists, True), (scope.admits, False)):
            if keep is None or not found:
                continue
            kept = {
                (pack, entity_id)
                for pack in {match.pack_id for match in found}
                for entity_id in keep(
                    pack,
                    list(
                        dict.fromkeys(m.entity_id for m in found if m.pack_id == pack)
                    ),
                )
            }
            found = [
                match
                if (match.pack_id, match.entity_id) in kept
                else replace(match, refusal=Refusal.OUT_OF_SCOPE)
                for match in found
                if not drops or (match.pack_id, match.entity_id) in kept
            ]
        return found

    def _at_date(self, match: Match, successor: Callable[[str, str], str]) -> Match:
        """Return the match for the record that followed the one named."""
        if match.is_fixed:
            return match
        entity_id = successor(match.pack_id, match.entity_id)
        if entity_id == match.entity_id:
            return match
        records = self._catalogue.records(entity_id, match.pack_id)
        return (
            replace(match, record=records[0], entity_id=entity_id) if records else match
        )

    def _price(
        self, reading: _Reading, hit: _Hit, text: str, scope: Scope
    ) -> Match | None:
        """Price the differences, or return None if the name cannot be meant."""
        catalogue, words, class_ = self._catalogue, reading.words, hit.class_
        record, kind = catalogue.owner(hit.row)
        rules, home = catalogue.rules(record), catalogue.home(record)
        pack_id = catalogue.pack(record)
        if pack_id not in scope.packs or kind in (NameKind.CODE, NameKind.AREA):
            return None
        stored, own = catalogue.name(hit.row), catalogue.is_own(hit.row)
        name = standard_form(stored)
        corrections = reading.corrections
        # "Furr Development Agency" has no slip for "für": the name has no such word.
        theirs = split_words(stored)
        # "Ipsen (United Kingdom)" has none for "Inseln", and the letter "ħ" of
        # "Ħamrun" is in no name of Cameroon.
        light = LIGHT_WORDS[class_] - FUNCTION_WORDS
        unmeant = FUNCTION_WORDS - {*theirs}
        if any(
            c.meant in unmeant
            or (class_ == "company" and c.typed in LEGAL_FAMILY)
            or (c.distance > 1 and c.meant in light and c.meant not in theirs)
            or (class_ == "country" and not _romanized(text) <= _romanized(name))
            # "Sudan (SU)" has a code that is not known, and no slip for "Sud".
            or (class_ == "country" and _is_code_beside(c.typed, text))
            for c in corrections
        ) or (
            not own
            and self._is_written_otherwise(
                reading, name, text, rules, any_case=scope.any_case
            )
        ):
            return None
        # Another letter makes other initials, as in "the USAF" and "UN DPO".
        initials = _written_content(name)
        other_initials = (
            len(initials) < 9
            and initials.isupper()
            and any(
                c.distance > 1 and text.isupper()
                if len(initials) > 6
                else not _doubles_a_letter(*c)
                for c in corrections
            )
        )
        if hit.missing and (
            rules.name == COUNTRY_TYPE or not LIMITS.isdisjoint(hit.missing)
        ):
            return None
        if len(words) == 1 and words[0].isdigit() and _plain(text) != _plain(name):
            return None  # "0915" is another number than "915"

        notes: list[str] = []
        price, slips, doubt = reading.price, 0.0, 0.0
        body = content(words, class_)
        fixed = {c.meant: c.distance for c in corrections}
        agree = float(sum(len(word) for word in body if word not in fixed))
        # "Primary School" says nothing in a list of primary schools.
        telling = (
            sum(len(w) for w in body if w not in fixed and not self._is_in_many_own(w))
            if own and corrections
            else agree
        )
        doubtful = [c for c in corrections if c.meant not in (*_LINKS, "for")]
        slips += _PRICES["small_slip"] * (len(corrections) - len(doubtful))
        for typed, meant, distance in doubtful:
            cost = bits_as_a_slip(typed, meant, distance, _PRICES)
            slips += cost
            new = bits_as_a_name(typed)
            if text.isupper() and len(words) == 1 and len(typed) < 7:
                new = min(new, _PRICES["initial"] * len(typed))
            known = reading.was_known + is_town_word(typed) * (
                _PRICES["town_word_in_name"] if agree else 1
            )
            if len(body if class_ == "company" else words) == 1:
                known += is_known_name(typed)
            if typed in _MISSPELLINGS:
                known = 0
            doubt += new - cost - known * _PRICES["known_word"]
            if len(corrections) > 1 or len(words) > 1:
                notes.append(f'"{typed}" is read as "{meant}"')
        if doubtful:
            # Every country is listed, so "Republic of Chil" can be no other one.
            said = {*words} & {*theirs} & light if class_ == "country" else ()
            doubt += _PRICES["other_letters"] * sum(map(len, said))
            fame = _PRICES["fame"] * catalogue.prominence(record)
            doubt += rules.lead + (fame if rules.is_place else 0)
            doubt += min(telling * _PRICES["other_letters"], _PRICES["most_help"])
        agree += sum(len(word) - distance for word, distance in fixed.items())
        if hit.completed:
            price += _PRICES["cut"]
            notes.append(f'"{body[-1]}" is the start of "{hit.completed}"')
        if reading.cut:
            price += _PRICES["cut"]
            short, full = sorted(reading.cut, key=len)
            notes.append(f'"{short}" is the start of "{full}"')
        placed = scope.countries or reading.areas
        missing = hit.missing
        if missing and rules.class_ not in ("country", "place"):
            short = self._without_description(name, class_, home)
            if short != name and len(content(split_words(short), class_)) <= len(body):
                price += _PRICES["type_unsaid"]
                notes.append(f'the name also has "{" ".join(missing)}"')
                missing = []
        if missing and not (placed and catalogue.names_country(missing, home)):
            price += (
                _PRICES["own_missing_word"]
                if own and not rules.is_place
                else sum(self._price_of_missing(word, body, class_) for word in missing)
            )
            notes.append(f'the name also has "{" ".join(missing)}"')

        their_body = content(theirs, class_)
        is_whole = not missing
        if body != their_body[: len(body)] and sorted(body) == sorted(their_body):
            is_whole = False
            if not (_BREAK.search(text + name) and _is_turned(body, their_body)):
                price += _PRICES["order"]
                notes.append("the words have another order")
        if missing and not own and class_ != "company":
            is_topic = not KINDS.isdisjoint(missing) and KINDS.isdisjoint(body)
            if is_topic and sum(map(catalogue.telling, body)) < _PRICES["topic_bits"]:
                price += _PRICES["missing_word"]
        unsaid: set[str] = set()
        mine, other = ({w for w in side if w in light} for side in (words, theirs))
        if class_ == "country":
            # "Republik" is "Republic" in another language.
            unlike = {
                w for w in other - mine if not any(_is_same_form(w, m) for m in mine)
            }
            unsaid = {
                w for w in mine - other if not any(_is_same_form(w, o) for o in other)
            }
            price += _PRICES["missing_word"] * len(unlike)
            price += _PRICES["type_unsaid"] * bool(other and unsaid)
        if mine and other and not mine & other and not _share_form(mine, other):
            price += _PRICES["type_word"]
            notes.append(
                f'"{" ".join(sorted(mine))}" is not "{" ".join(sorted(other))}"'
            )
        if (rules.is_place or class_ == "country") and bool(mine) != bool(other):
            price += _PRICES["type_unsaid"]
            notes += _say_difference(sorted(mine), sorted(other))
        if _MARK.search(text) and _plain(name) != _plain(text):
            price += _PRICES["type_unsaid"]  # "C#" is not "C++"

        stops = theirs[-1] != words[-1] and (
            _stops_early(words, text)
            # "Write In" is not "Write".
            or (
                theirs[-1] in FUNCTION_WORDS - {*words, "the", *hit.missing}
                and {*theirs} - {*words} <= FUNCTION_WORDS
            )
        )
        if stops:
            price += _PRICES["missing_word"]
            notes.append("the text stops in the middle")
        # "S." cannot show the accent of "São".
        shown = name.split(maxsplit=1)[-1] if reading.cut_first else name
        lacks_accents = accents(text) != accents(shown)
        small = 0 if class_ == "country" else _letters_of_function_words(words, theirs)
        is_exact = not price and not corrections and _said(words) == _said(theirs)
        refusal = None
        is_coded = (
            bool(reading.also) and (pack_id, catalogue.entity_id(record)) in scope.coded
        )
        if not all(
            self._is_in(record, area, words, text)
            and not (corrections and record in area)
            for area in reading.areas
        ):
            refusal = Refusal.OTHER_AREA
        elif (
            rules.class_ != "country"
            and not own
            and home
            and scope.countries
            and home not in scope.countries
            and catalogue.names_country(theirs, home)
        ):
            refusal = Refusal.OTHER_AREA  # "Russia" in France is no agency of Russia
        elif own and any(map(str.isdecimal, reading.note)):
            refusal = Refusal.OTHER_NUMBER  # the caller can number the records
        elif reading.also and not is_coded and not self._is_also(record, reading):
            if reading.unmarked:
                return None
            refusal = Refusal.OTHER_NAME_IN_BRACKETS
        elif other_initials or (
            doubtful
            and doubt - price + (own and not reading.was_known) * _PRICES["own_bits"]
            < _PRICES["bits"]
        ):
            refusal = Refusal.NAME_OF_ITS_OWN
        elif missing and _is_general(body, missing, text):
            refusal = Refusal.OTHER_WORDS
        elif (
            price + small > agree
            or (class_ == "country" and not self._takes_phrase(words, theirs))
            or (rules.is_place and not own and self._is_state(words, theirs))
            or (class_ == "country" and _cuts_a_word(words, theirs))
            or (
                labels(text, in_capitals=class_ not in ("country", "place"))
                & {*words} - {*theirs}
                and run_together(words) != run_together(theirs)
            )
            or (stops and not hit.missing)
            or (lacks_accents and not scope.folds)
            or (scope.exact_only and not is_exact)
        ):
            refusal = Refusal.TOO_DIFFERENT
        elif (
            rules.national
            and home
            and not own
            and not (reading.areas or home in scope.countries)
            and not self._identifies(
                [hit.completed if hit.completed and w == body[-1] else w for w in words]
                if hit.missing or not is_whole
                else theirs,
                record,
                text,
                is_whole=is_whole,
                elsewhere=bool(scope.countries),
                lacks_country=kind is NameKind.WITHOUT_COUNTRY
                or catalogue.names_country(hit.missing, home),
            )
        ):
            refusal = Refusal.NEEDS_COUNTRY
        return Match(
            record,
            pack_id,
            catalogue.entity_id(record),
            name,
            stored,
            price=price + slips,
            agree=agree + slips,
            notes=tuple(notes),
            corrections=corrections,
            refusal=refusal,
            with_area=bool(reading.areas),
            is_exact=is_exact,
            is_partial=bool(missing),
            is_own=own,
            is_shortened=is_exact and catalogue.is_shortened(hit.row),
            is_main=catalogue.is_main(hit.row),
            is_fixed=kind is NameKind.WHOLE,
            is_coded=is_coded,
            country_named=home
            if rules.national and home and catalogue.names_country(theirs, home)
            else None,
            stops_early=stops,
            lacks_accents=lacks_accents,
            lacks_country=kind is NameKind.WITHOUT_COUNTRY,
            unsaid=frozenset(unsaid),
            accounts=not price
            and [w for w in words if w not in FUNCTION_WORDS]
            == [w for w in theirs if w not in FUNCTION_WORDS],
        )

    def _takes_phrase(self, words: list[str], name: list[str]) -> bool:
        """Whether what the text has before the name of a country can stand there.

        "Republic of" can, but "State of Georgia" is not the country.
        """
        before = words[: -len(name)]
        if words[: len(name)] == name and (
            behind := _FORMS_OF_STATE & {*words[len(name) :]}
        ):
            # "Czech Republic" has the form of "Republic of", and "Kuba Kingdom" none.
            return any(
                ("before_country", "") in self._said_of([form, *link])
                for form in behind
                for link in ([], *([word] for word in FUNCTION_WORDS))
            )
        if words[-len(name) :] != name or _FORMS.isdisjoint(before):
            return True
        return ("before_country", "") in self._said_of(before) and (
            "never_behind_phrase",
            "",
        ) not in self._said_of(name)

    def _is_repeat(self, record: int, text: str, words: list[str]) -> bool:
        """Whether the text has the country in *words* twice, or also its code."""
        rest = Counter(split_words(text)) - Counter(words)
        if [*rest] == [(self._catalogue.home(record) or "").casefold()]:
            return True
        return ({*words} ^ {*rest}) <= LIGHT_WORDS["country"] | FUNCTION_WORDS

    def _is_state(self, words: list[str], name: list[str]) -> bool:
        """Whether the text means a state, and a place has only the name of a country.

        "Brazil State" is not the town of Brazil in Indiana. "State of Georgia" is a
        name of that state.
        """
        forms = _FORMS_OF_STATE - {*name}
        return not forms.isdisjoint(words) and bool(
            self._countries_of(self._catalogue.areas(name, codes=False))
        )

    def _countries_of(self, records: Iterable[int]) -> set[int]:
        rules = self._catalogue.rules
        return {one for one in records if rules(one).name == COUNTRY_TYPE}

    def _is_in(self, record: int, area: Set[int], words: list[str], text: str) -> bool:
        """Whether *area* holds the record, or is another name of it.

        A country is in another only if the data say so, as with Macao.
        """
        if self._countries_of([record]) and (named := self._countries_of(area)):
            if record not in named:
                return self._catalogue.has_parent(record, named)
            # "Gambia, The Gambia" and "Kenya KEN", and not "Korea, South Korea".
            return (
                len(named) == 1
                and self._countries_of(self._catalogue.areas(words)) == {record}
                and self._is_repeat(record, text, words)
            )
        if self._catalogue.rules(record).class_ not in ("country", "place"):
            # A body of one country is not that of a continent: "Bank of Asia".
            area = self._within_country(frozenset(area))
        if record in area:
            # "Salzburg State, Salzburg" can be the state. "Iowa City, Iowa" is not the
            # state of Iowa, which no name calls a city.
            names = self._catalogue.names_of(record)
            other = {*split_words(text)} - {*words} - FUNCTION_WORDS
            return other <= {word for name in names for word in split_words(name)}
        return self._catalogue.is_inside(record, area)

    def _is_written_otherwise(
        self,
        reading: _Reading,
        name: str,
        text: str,
        rules: TypeRules,
        *,
        any_case: bool,
    ) -> bool:
        """Whether a shipped name is only meant when it is written in another way."""
        if reading.price and not (reading.note and rules.name == COUNTRY_TYPE):
            return True  # "Merck KGaA" is not "Merck"
        words, initials = reading.words, _written_content(name)
        if (
            initials == name.removeprefix("The ")
            and "." not in text.rstrip(".")
            and ("ambiguous_code", "") in self._said_of(words)
        ):
            return True  # other publishers have the code for another place
        if text.replace(".", "") == name.replace(".", ""):
            return False  # "US of A", whose "of" is in small letters
        written = re.sub(r"^[Tt]he ", "", text)
        if written.isupper() or ("." in name and _POINTED.fullmatch(written)):
            return False  # "u.s.", and not "p.s.", which is no name of Palestine
        if (
            not (any_case and written.casefold() == name.casefold())
            and _is_short_capitals(initials)
            and not reading.corrections
            and (
                len(initials) < 4
                or initials.casefold() != "".join(words)
                or self._is_ordinary(words[0])
            )
        ):
            return True
        return _is_another_way(text, name, words, rules)

    def _price_of_missing(self, word: str, body: list[str], class_: str) -> float:
        """Return the price of a word left out.

        What companies add to a name of their own, such as "Technologies", is cheap.
        """
        common = self._catalogue.word_use(word).follows >= _PRICES["common_start"]
        if (
            class_ == "company"
            and common
            and not any(is_town_word(w) or self._is_ordinary(w) for w in body)
        ):
            return _PRICES["descriptor"]
        return _PRICES["missing_word"]

    def _is_also(self, record: int, reading: _Reading) -> bool:
        """Whether the bracket holds the initials of the name or another name."""
        if is_initials_of("".join(reading.also), reading.words):
            return True
        class_ = self._catalogue.rules(record).class_
        if {*reading.also} in ({*reading.words}, {"country"} & {class_}):
            return True
        if class_ == "company" and (
            reading.also[0] == "class" or {*reading.also} <= {*reading.words}
        ):
            return True  # a class of shares, or the short name of the company
        return self._has_name(record, reading.also)

    def _has_name(self, record: int, words: list[str]) -> bool:
        rows = self._catalogue.bag(words)
        return any(self._catalogue.owner(row)[0] == record for row, _ in rows)

    def _without_description(self, name: str, class_: str, home: str | None) -> str:
        """Return *name* without what it adds about itself, as in "FSD Africa (FSDA)".

        After a dash stands a description if the name has its country: "Caixa Geral de
        Depósitos - Portuguese Public Bank". Otherwise it is a part of the body before
        the dash, except in the name of a company.
        """
        if described := _DESCRIPTION.search(name):
            name = name[: described.start()]
        if dash := _DASH.search(name):
            has_country = home is not None and any(
                self._catalogue.begins_like_country(word, home)
                for word in split_words(name)
            )
            if class_ == "company" or has_country:
                return name[: dash.start()]
        return name

    def _alone_has_name(self, record: int, words: list[str]) -> bool:
        rows = self._catalogue.bag(words)
        return {self._catalogue.owner(row)[0] for row, _ in rows} == {record}

    def _identifies(
        self,
        words: list[str],
        record: int,
        text: str,
        *,
        is_whole: bool,
        elsewhere: bool = False,
        lacks_country: bool = False,
    ) -> bool:
        """Whether a name of a national body identifies it without its country.

        With *elsewhere*, the caller names another country. "National Science
        Foundation" is then a body of that country, and "Statistics Canada" is not.
        Initials in brackets then count as they do alone: "(MEF)" in Cambodia says no
        more than "MEF". With *lacks_country*, the name has its country in front or
        behind, and the text does not say it, as in "Department of Housing".

        If one of its names needs the country, so do its translations. Its initials
        need it if each of its full names does: "MAG" could be any "Ministry of
        Agriculture", and "USDA" is that of the United States. A few initials that only
        one body has, such as "HHS", are listed as names that identify it.
        """
        home = self._catalogue.home(record)
        facts = self._facts.get(" ".join(words), frozenset())
        listed = {
            kind
            for kind, country in facts
            if country == home or kind == "needs_country"
        }
        if "identifies" in listed:
            return True
        if any(
            self._alone_has_name(record, said := split_words(initials))
            and (
                not elsewhere
                or self._identifies(said, record, "", is_whole=True, elsewhere=True)
            )
            for initials in _INITIALS_IN_BRACKETS.findall(text)
        ):
            return True
        if "needs_country" in listed or len("".join(words)) < 3:
            return False
        parts = (
            words[i:j]
            for i in range(len(words))
            for j in range(i + 1, min(len(words), i + 4) + 1)
        )
        says_country = any(self._catalogue.names_country(part, home) for part in parts)
        if (
            elsewhere
            and not says_country
            and (lacks_country or self._is_generic(words))
        ):
            return False
        if is_whole and len(words) == 1:
            return self._has_full_name_of_its_own(record) and not (
                elsewhere and self._is_short_for_shared(words[0], record)
            )
        return (
            says_country
            or (is_whole and record not in self._shared_names)
            or any(
                self._catalogue.word_use(word).national == 1
                and self._catalogue.begins_like_country(word, home)
                for word in words
                if word not in FUNCTION_WORDS
            )
        )

    def _is_generic(self, body: list[str]) -> bool:
        """Whether many countries can have a body with a name of these words."""
        catalogue = self._catalogue
        body = [word for word in body if word not in FUNCTION_WORDS]
        return (
            len(body) > 1
            and max(map(catalogue.telling, body)) < _PRICES["generic_bits"]
        )

    # The decision

    def _choose(
        self, found: list[Match], text: str, scope: Scope, *, typed: str
    ) -> Decision | None:
        """Return the record that fits best, those that fit equally, or None."""
        catalogue = self._catalogue
        fitting = [match for match in found if match.refusal is None]
        # "Sudan (SUD)" is Sudan with its code, and not "Sud Sudan".
        fitting = [match for match in fitting if match.is_coded] or fitting
        if scope.countries and any(
            match.refusal is Refusal.OUT_OF_SCOPE
            and match.is_exact
            and catalogue.rules(match.record).name == COUNTRY_TYPE
            for match in found
        ):
            # Nothing similar stands in for a country that the call rules out.
            # "La France" in the United States is not "France".
            fitting = [
                match
                for match in fitting
                if match.is_exact and _likeness(text, match) < _OTHER_WORDS
            ]
        fitting = [match for match in fitting if not self._is_of_other(match)]
        if _is_short_capitals(_plain(text).upper()) and any(
            match.refusal is Refusal.OUT_OF_SCOPE and _plain(match.name) == _plain(text)
            for match in found
        ):
            # "EU" among countries is not "É.-U.", the French initials of the US.
            fitting = [match for match in fitting if not match.lacks_accents]
        if not fitting:
            return None
        if catalogue.rules(fitting[0].record).national and not (
            scope.country and catalogue.home(fitting[0].record) == scope.country
        ):
            fitting += [m for m in found if m.refusal is Refusal.NEEDS_COUNTRY]
        best: dict[int, Match] = {}
        for match in sorted(
            fitting, key=lambda match: (match.price, _likeness(text, match))
        ):
            best.setdefault(match.record, match)
        most = next(iter(best.values())).price + _PRICES["margin"]
        best = {r: m for r, m in best.items() if m.price <= most}
        if scope.country:
            near = [r for r in best if catalogue.home(r) == scope.country]
            if near:
                best = {r: m for r, m in best.items() if r in near or m.is_own}
        if scope.parents:
            within = [r for r in best if catalogue.leads_to(r, scope.parents)]
            best = {r: best[r] for r in within or best}
        # "RU" is the code of Russia before it is a name of the United Kingdom.
        sure = {
            catalogue.rules(r).name
            for r, m in best.items()
            if m.code_system is not None or (m.is_own and not m.price)
        }
        best = {
            r: m
            for r, m in best.items()
            if m.code_system is not None
            or m.is_own
            or catalogue.rules(r).name not in sure
        }
        namesakes = list(best.values())
        named = {catalogue.home(r) for r in self._countries_of(best)}
        has_place = any(catalogue.rules(r).class_ in ("country", "place") for r in best)
        # A body with only the name of its country is not meant before a place.
        best = {
            r: m
            for r, m in best.items()
            if m.is_own
            or not catalogue.rules(r).national
            or not (catalogue.home(r) in named or (has_place and m.country_named))
        }
        # The region "Dubai" is one of the country's places, and not one of the world.
        places = {catalogue.home(r) for r in best if catalogue.rules(r).is_place}
        best = {
            r: m
            for r, m in best.items()
            if m.is_own
            or not catalogue.rules(r).is_region
            or not catalogue.home(r)
            or catalogue.home(r) not in places
        }
        closest = min(_likeness(text, match) for match in best.values())
        matches = [m for m in best.values() if _likeness(text, m) == closest]
        # A caller's records can differ only in a mark, as "Yahoo" and "Yahoo!". In the
        # shipped data, the mark says only which source a name is from.
        written = [m for m in matches if m.stored.casefold() == typed.casefold()]
        if any(m.is_own for m in written):
            matches = written
        matches += self._better_known(matches, best.values(), text)
        if len({match.corrections for match in matches}) == 1:
            matches = self._most_prominent(matches, text)
        kinds = {catalogue.rules(match.record).name for match in matches}
        return Decision(
            matches=tuple(matches),
            outranked=tuple(
                match
                for match in namesakes
                if match.is_exact
                and catalogue.rules(match.record).name not in kinds
                and _likeness(text, match) == closest
            ),
        )

    def _is_of_other(self, match: Match) -> bool:
        """Whether a form that the name lacks is in that of a like-named country.

        "People's Republic of Korea" is not "Republic of Korea": the other Korea has
        "People's" in its name.
        """
        catalogue = self._catalogue
        body = content(split_words(match.name), "country")
        owners = [
            {
                catalogue.owner(row)[0]
                for row in set.intersection(
                    *(set(catalogue.rows_with(word)) for word in (form, *body))
                )
            }
            for form in match.unsaid
        ]
        return any(
            match.record not in records and self._countries_of(records)
            for records in owners
        )

    def _better_known(
        self, closest: list[Match], all_: Iterable[Match], text: str
    ) -> list[Match]:
        """Return the places far better known than those written most like the text.

        People leave out accents, so "Sao Paulo" is not the village stored like that.
        "San Antonio, Texas" is not a place with the state in its name.
        """
        rules, prominence = self._catalogue.rules, self._catalogue.prominence
        if any(
            m.is_own or m.corrections or not rules(m.record).is_place for m in closest
        ):
            return []
        words = split_words(text)
        least = _PRICES["prominence_ratio"] * max(prominence(m.record) for m in closest)
        return [
            match
            for match in all_
            if match not in closest
            and rules(match.record).is_place
            and prominence(match.record) >= least > 0
            and (
                (
                    match.lacks_accents
                    and match.is_main
                    and split_words(match.name) == words
                )
                or (match.with_area and _BREAK.search(text))
            )
            and not match.corrections
            and not (match.lacks_accents and accents(text))
        ]

    def _most_prominent(self, matches: list[Match], text: str) -> list[Match]:
        catalogue = self._catalogue
        rank = max(catalogue.rules(match.record).rank for match in matches)
        # What the caller added is no less likely than what was there.
        added = {match.record for match in matches if match.is_own}
        all_added = len(added) == len(matches)
        if all_added:
            added = set()
            all_added = all(match.code_system is None for match in matches)
        # "Nato" can be the town, whose name is written so, as well as NATO.
        is_written_so = any(
            match.name == text and catalogue.rules(match.record).rank == rank
            for match in matches
        )
        matches = [
            match
            for match in matches
            if match.record in added
            or catalogue.rules(match.record).rank == rank
            or (match.name == text and (all_added or not is_written_so))
        ]
        matches.sort(key=lambda m: (-catalogue.prominence(m.record), not m.is_main))
        rules = [catalogue.rules(match.record) for match in matches]
        if not all(r.is_place for r in rules) and not all(r.is_region for r in rules):
            records = {match.record for match in matches}
            if all(r.class_ == "country" for r in rules):
                # The Kingdom of Denmark is the country before the realm around it.
                realms = {
                    one
                    for one in records
                    for other in records - {one}
                    if catalogue.is_inside(other, {one})
                }
                return [m for m in matches if m.record not in realms] or matches
            whole = [
                match
                for match in matches
                if match.record in added
                or not catalogue.is_inside(match.record, records - {match.record})
            ]
            return whole or matches
        top = matches[0].record
        others = [m for m in matches[1:] if not self._is_same_place(top, m.record)]
        if others:
            second = catalogue.prominence(others[0].record)
            ratio = _PRICES["prominence_ratio"]
            if not catalogue.prominence(top) >= ratio * second > 0:
                return matches
        return [self._city_of(matches)]

    def _city_of(self, matches: list[Match]) -> Match:
        """Return the city, if the most prominent match is the region around it."""
        catalogue, top = self._catalogue, matches[0].record
        least = catalogue.prominence(top) / _PRICES["prominence_ratio"]
        return next(
            (
                match
                for match in matches
                if catalogue.rules(match.record).name == CITY_TYPE
                and self._is_same_place(top, match.record)
                and catalogue.prominence(match.record) >= least
            ),
            matches[0],
        )

    def _is_same_place(self, one: int, other: int) -> bool:
        catalogue = self._catalogue
        if catalogue.is_inside(one, {other}) or catalogue.is_inside(other, {one}):
            return True
        if all(catalogue.rules(record).is_region for record in (one, other)):
            return True
        distance, near = catalogue.distance(one, other), _PRICES["same_place_km"]
        kinds = {catalogue.rules(record).name == CITY_TYPE for record in (one, other)}
        if distance != distance:  # noqa: PLR0124 - one has no place
            return len(kinds) == 2 and catalogue.home(one) == catalogue.home(other)
        if len(kinds) == 2 and catalogue.home(one) == catalogue.home(other):
            near = _PRICES["city_of_region_km"]
        return distance < near

    def _nearest(
        self, text: str, words: list[str], scope: Scope, *, most: int = 0
    ) -> list[Match]:
        """Return the names that share the most telling words with the text.

        With *most*, as many records are read, and only those that the call searches.
        """
        catalogue = self._catalogue
        said = [word for word in words if word not in FUNCTION_WORDS]
        typed = list(dict.fromkeys(said))
        weights: dict[int, float] = {}
        meant_by: dict[str, str] = {}
        total = 0.0
        for word in typed:
            check_deadline(scope.deadline)
            forms = [word]
            if not catalogue.word_use(word).known and len(word) > 2:
                near = [(OSA.distance(word, w), w) for w in catalogue.near_words(word)]
                # "Taiw" is sooner a start of "Taiwan" than "Thai" with two slips.
                starts = [(d, w) for d, w in near if d == 2 and w.startswith(word)]
                if starts:
                    near = [(d, w) for d, w in near if d == 1] + starts
                forms = [
                    w
                    for d, w in sorted(near)
                    if d <= 1 + (min(len(word), len(w)) > 3)
                    and not tells_apart(word, w)
                ][:8]
            best = 0.0
            for form in forms:
                rows = catalogue.rows_with(form)
                weight = catalogue.telling(form)
                meant_by.setdefault(form, word)
                best = max(best, weight)
                if len(rows) < _MANY_NAMES or not weights:
                    for row in rows:
                        weights[row] = weights.get(row, 0.0) + weight
            total += best or catalogue.telling(word)
        found: dict[int, Match] = {}
        if most and scope.exists is not None:
            weights = self._only_existing(weights, scope.exists)
        many = max(_MAX_NEAR_ROWS, 3 * most)  # a record has several names
        ranked = heapq.nlargest(many, weights, key=weights.__getitem__)
        for row in ranked:
            record, kind = catalogue.owner(row)
            if catalogue.pack(record) not in scope.packs or kind in (
                NameKind.CODE,
                NameKind.AREA,
            ):
                continue
            theirs = [
                w for w in split_words(catalogue.name(row)) if w not in FUNCTION_WORDS
            ]
            shared = {meant_by[w]: w for w in theirs if w in meant_by}
            extra = [word for word in typed if word not in shared]
            lacking = list(
                (Counter(theirs) - Counter(shared.get(w, w) for w in said)).elements()
            )
            price = total - weights[row] + sum(map(catalogue.telling, lacking))
            match = Match(
                record,
                catalogue.pack(record),
                catalogue.entity_id(record),
                standard_form(catalogue.name(row)),
                catalogue.name(row),
                price=price,
                agree=weights[row],
                unlike=OSA.distance(text, catalogue.name(row)),
                notes=_say_difference(extra, lacking),
                corrections=tuple(
                    Correction(word, form, OSA.distance(word, form))
                    for word, form in shared.items()
                    if word != form
                ),
                refusal=_why_other(extra, lacking),
                is_partial=True,
            )
            if record not in found or _difference(match) < _difference(found[record]):
                found[record] = match
        kept = self._filter(sorted(found.values(), key=_difference), scope)
        return [match for match in kept if match.refusal is not Refusal.OUT_OF_SCOPE]

    def _only_existing(
        self,
        weights: dict[int, float],
        exists: Callable[[str, list[str]], Iterable[str]],
    ) -> dict[int, float]:
        """Return the rows of *weights* whose records the call searches."""
        catalogue = self._catalogue
        owners = {row: catalogue.owner(row)[0] for row in weights}
        by_pack: dict[str, dict[str, list[int]]] = {}
        for record in dict.fromkeys(owners.values()):
            ids = by_pack.setdefault(catalogue.pack(record), {})
            ids.setdefault(catalogue.entity_id(record), []).append(record)
        kept = {
            record
            for pack, ids in by_pack.items()
            for entity_id in exists(pack, list(ids))
            for record in ids[entity_id]
        }
        return {row: w for row, w in weights.items() if owners[row] in kept}

    def _refuse(
        self, text: str, words: list[str], scope: Scope, refused: list[Match]
    ) -> Decision:
        """Return the closest names, as an answer if they only lack their country."""
        ranked = sorted(refused, key=lambda match: match.price - match.agree)
        shared = [
            match
            for match in ranked
            if match.refusal is Refusal.NEEDS_COUNTRY and not match.is_partial
        ]
        if (
            shared
            and shared[0].price - shared[0].agree <= ranked[0].price - ranked[0].agree
        ):
            return Decision(matches=_one_each(shared), needs_country=True)
        if any(match.is_exact for match in ranked):
            return Decision(near=_one_each(ranked)[:_MAX_NEAR])
        if all(map(self._is_known, words)):
            # Names with the word itself are closer than those two slips away.
            ranked = [m for m in ranked if sum(c.distance for c in m.corrections) < 2]
            ranked += self._nearest(text, words, scope)
            ranked.sort(key=lambda m: (bool(m.corrections), _difference(m)))
        else:
            ranked += self._nearest(text, words, scope)
            ranked.sort(key=_difference)
        near = _one_each(ranked)
        # "African" is in many names, and can also mean "Africa".
        corrected = [match for match in near[_MAX_NEAR - 1 :] if match.corrections]
        last = (corrected or near[_MAX_NEAR - 1 :])[:1]
        return Decision(near=(*near[: _MAX_NEAR - 1], *last))


def _is_general(body: list[str], missing: list[str], text: str) -> bool:
    """Whether the text has too general a meaning to stand for a longer name.

    "Foundations" only says what the body is. "Foreign companies" are many, and no body
    whose name begins with "Foreign", but "Microsoft companies" can be Microsoft Corp.
    """
    if len(body) == 1 and body[0] in KINDS:
        return True
    left_out = {split_words(text)[-1]} - {*body}
    return left_out == {"companies"} and not LEGAL_FAMILY.keys() >= {*missing}


@cache
def _function_word_near(typed: str) -> str | None:
    """Return the function word that *typed* differs from by one letter."""
    return next(
        (
            word
            for word in ("and", "of", "the", "for")
            if typed not in FUNCTION_WORDS and OSA.distance(typed, word) == 1
        ),
        None,
    )


def _romanized(text: str) -> frozenset[str]:
    """Return the marks that romanized names of places have, as in "Ḥalab"."""
    return _ROMANIZED & {*unicodedata.normalize("NFD", text.casefold())}


def _is_same_form(one: str, other: str) -> bool:
    """Whether two words for the form of a state differ in one letter."""
    return one == other or (
        min(map(len, (one, other))) > 5 and OSA.distance(one, other) < 2
    )


def _is_cut(typed: str, meant: str, name: str) -> bool:
    """Whether one word is the start of the other, as in "Gen. Hospital".

    A start in the name counts only if a full stop shows that it is one.
    """
    if min(len(typed), len(meant)) < _SHORTEST_START:
        return False
    return meant.startswith(typed) or (
        typed.startswith(meant) and f"{meant}." in name.casefold()
    )


_MARKED_CODE: Final = re.compile(r"[,(\[]\s*([^\W\d_]{2,3})[)\]]?[\s.]*$")


def _is_code_beside(word: str, text: str) -> bool:
    """Whether *word* is written like a code beside a name.

    Brackets or a comma show it in capitals or small letters, and else only its own
    capitals do. "Korea (Sth)" has no code.
    """
    if (marked := _MARKED_CODE.search(text)) is not None:
        code = marked[1]
        return code.casefold() == word and (code.isupper() or code.islower())
    return not text.isupper() and (code_beside(text) or "").casefold() == word


def _is_settled(match: Match) -> bool:
    """Whether the text is this name as it is, so no word of it is misspelt."""
    return not (
        match.with_area
        or match.stops_early
        or match.refusal is Refusal.OTHER_NAME_IN_BRACKETS
    )


def _difference(match: Match) -> float:
    """Return how much differs for what agrees."""
    if not match.agree:
        return math.inf
    return (match.price + _PRICES["near_letter"] * match.unlike) / match.agree


def _joins(words: Iterable[str]) -> bool:
    """Whether *words* begin with "and", so that they add to what is beside them."""
    return not _CONJUNCTIONS.isdisjoint(
        itertools.takewhile(FUNCTION_WORDS.__contains__, words)
    )


def _most_slips(typed: str, meant: str) -> int:
    """Return how many slips can lie between two words: one if they are short."""
    return 2 if min(len(typed), len(meant)) > 4 else 1


def _doubles_a_letter(typed: str, meant: str, distance: int) -> bool:
    """Whether a letter is doubled or single by mistake, as in "COMESSA"."""
    single = [re.sub(r"(.)\1", r"\1", word) for word in (typed, meant)]
    return distance == 1 and single[0] == single[1] and len(meant) > 4


def _with_digits(words: list[str]) -> list[str]:
    """Return *words* with "v" and "x" between them as the numbers 5 and 10."""
    return [
        words[0],
        *(number_in_digits(w) or w if w in ("v", "x") else w for w in words[1:]),
    ]


def _is_another_way(text: str, name: str, words: list[str], rules: TypeRules) -> bool:
    """Whether a short or common word is the name only when written like the name.

    "hue" is not "Hue", "Ira" is not "Irã", and "Islands" is not "Island".
    """
    if rules.class_ not in ("country", "place") or len(words) > 1:
        return False
    if words[0] in COMMON_SPELLINGS and _plain(text) != _plain(name):
        return True
    return len(words[0]) < 4 and not name.isupper() and name not in text


def _why_other(extra: list[str], lacking: list[str]) -> Refusal:
    """Return why a name that shares words with the text is another one."""
    if not extra and not lacking:
        return Refusal.NAME_OF_ITS_OWN
    sides = (extra, lacking)
    if all(any(map(_has_digit, side)) for side in sides) or all(
        map(_has_digit, extra + lacking)
    ):
        return Refusal.OTHER_NUMBER
    if all(any(map(is_direction, side)) for side in sides):
        return Refusal.OTHER_DIRECTION
    return Refusal.OTHER_WORDS


def _has_digit(word: str) -> bool:
    return _DIGIT.search(word) is not None


def _say_difference(extra: list[str], lacking: list[str]) -> tuple[str, ...]:
    notes = []
    if extra:
        notes.append(f'the name does not have "{" ".join(extra)}"')
    if lacking:
        notes.append(f'the name also has "{" ".join(lacking)}"')
    return tuple(notes)


def _one_each(matches: list[Match]) -> tuple[Match, ...]:
    first: dict[int, Match] = {}
    for match in matches:
        first.setdefault(match.record, match)
    return tuple(first.values())


def _share_form(mine: set[str], other: set[str]) -> bool:
    forms = ({LEGAL_FAMILY.get(word, word) for word in side} for side in (mine, other))
    return bool(set.intersection(*forms))


def _letters_of_function_words(words: list[str], theirs: list[str]) -> int:
    """Count the letters of the function words that only one side has."""
    other = {word for word in {*words} ^ {*theirs} if word in FUNCTION_WORDS}
    return sum(len(word) for word in other - {"the"})


def _said(words: list[str]) -> str:
    """Return the letters of the words that say something, in one order."""
    said = [word for word in words if word not in FUNCTION_WORDS] or words
    return "".join(sorted("".join(said)))


def _is_turned(body: list[str], other: list[str]) -> bool:
    """Whether *other* begins in the middle of *body*, as around a comma."""
    return any(body[i:] + body[:i] == other for i in range(len(body)))


def _written_content(name: str) -> str:
    """Return the words that say something, run together: "US" for "the US of A"."""
    words = name.replace(".", "").split()
    return "".join(w for w in words if w.casefold() not in FUNCTION_WORDS) or name


def _is_short_capitals(name: str) -> bool:
    return len(name) <= _SHORT and name.isupper() and without_accents(name).isascii()


def _cuts_a_word(words: list[str], theirs: list[str]) -> bool:
    """Whether the text can have the start of "democratic": "Congo, De. Rep.".

    It is a small word if it joins two parts, as in "Republic de Congo", or begins
    the text, as in "de Cuba".
    """
    for before, word, after in zip(["", *words], words, [*words[1:], ""], strict=False):
        if word in theirs or word not in _STARTS_OF_KINDS | {*_LINKS, "do"}:
            continue
        if before not in _FORMS and after in _FORMS:
            return True  # "Congo, De. Rep."
        if word not in _STARTS_OF_KINDS:
            continue
        if len(word) > 1:
            if not after and before not in _FORMS:
                return True  # "Congo, De.", and not "Cuba, República de"
        elif not before or not after:
            return True
        elif before in _FORMS and (after in FUNCTION_WORDS or after[0] not in "aeiouh"):
            return True  # "Rep. D. Congo", and not "République d'Irlande"
    return False


def _stops_early(words: list[str], text: str) -> bool:
    """Whether the text ends where a name goes on, as in "Asia and the"."""
    if _HANGING.search(text):
        return True
    last = next((word for word in reversed(words) if word != "the"), "the")
    return last in FUNCTION_WORDS - {"the"} and not _BREAK.search(text)


def _likeness(text: str, match: Match) -> int:
    """Return how closely a text is written like the name, 0 for the same."""
    if match.lacks_accents:
        return 6
    if match.lacks_country:
        return 5
    words, theirs = split_words(text), split_words(match.name)
    return next(
        (
            i
            for i, same in enumerate(
                (
                    not match.is_shortened
                    and without_end_stop(text).casefold()
                    == without_end_stop(match.name).casefold(),
                    _plain(text) == _plain(match.name),
                    theirs in (words, *_with_saint(text, words)),
                    sorted(theirs) == sorted(words),
                )
            )
            if same
        ),
        _OTHER_WORDS,
    )


def _with_saint(text: str, words: list[str]) -> list[list[str]]:
    """Return *words* with the first "S." as "Saint" or "São", and as "San", not "South"."""
    if words[0] == "south" and text[:2].casefold() in ("s.", "s "):
        return [[saint, *words[1:]] for saint in ("st", "san")]
    return []


def _plain(text: str) -> str:
    return text.replace(".", "").strip().casefold()
