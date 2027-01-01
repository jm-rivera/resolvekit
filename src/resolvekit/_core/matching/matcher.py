"""Decide which record a text names.

Each difference between a text and a name has a price, paid in letters that agree.
The prices are in ``data/prices.json``.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from functools import cache
from typing import Final, NamedTuple

from rapidfuzz.distance import OSA

from resolvekit._core.linking.exact_code import check_deadline
from resolvekit._core.matching.catalogue import CITY_TYPE, Catalogue
from resolvekit._core.matching.index import (
    CLASS_OF_TYPE,
    COUNTRY_TYPE,
    NATIONAL_TYPES,
    NameKind,
)
from resolvekit._core.matching.spelling import (
    bits_as_a_name,
    bits_as_a_slip,
    is_town_word,
)
from resolvekit._core.matching.words import (
    BRACKET,
    CLASSES,
    FUNCTION_WORDS,
    LEGAL_FAMILY,
    LIGHT_WORDS,
    accents,
    content,
    is_initials_of,
    labels,
    load_data,
    similar_spellings,
    split_words,
    tells_apart,
)
from resolvekit._core.util.name_forms import (
    name_and_short_name,
    without_closing_marks,
)

_PRICES: Final[dict[str, float]] = load_data("prices.json")
_NATIONAL_CLASSES: Final = frozenset(
    CLASS_OF_TYPE.get(name, "other") for name in NATIONAL_TYPES
)
_MAX_AREA_WORDS: Final = 6
_MAX_LEADING_COUNTRY: Final = 3
_MAX_MISSPELT: Final = 3
_MAX_CORRECTIONS: Final = 64
_SHORT: Final = 5
_BREAK: Final = re.compile(r"[,()]")
# What a name adds about itself, as in "FSD Africa (FSDA)".
_DESCRIPTION: Final = re.compile(r"\s*[(\[]|\s[-–—]\s")  # noqa: RUF001 - a dash
_HANGING: Final = re.compile(r"\w\s+[-–—]\s*$")  # noqa: RUF001 - a dash
_INITIALS_IN_BRACKETS: Final = re.compile(r"\(([A-Z]{3,})\)")
_MARK: Final = re.compile(r"[^\w\s.,;:&'’`()\[\]-]")  # noqa: RUF001 - an apostrophe


class Refusal(Enum):
    """Why a name that resembles the text is not what it names."""

    OUT_OF_SCOPE = auto()  # the call rules the record out
    OTHER_AREA = auto()
    OTHER_NAME_IN_BRACKETS = auto()
    NEEDS_COUNTRY = auto()
    NAME_OF_ITS_OWN = auto()  # the misspelt word can be a name that nobody listed
    TOO_DIFFERENT = auto()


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
    name: str
    price: float = 0.0
    agree: float = 0.0
    notes: tuple[str, ...] = ()
    corrections: tuple[Correction, ...] = ()
    refusal: Refusal | None = None
    with_area: bool = False
    is_exact: bool = False  # the text has the words of the name, and no others
    stops_early: bool = False
    lacks_accents: bool = False  # or has others
    is_partial: bool = False  # the name has more words
    is_own: bool = False  # the caller gave the record this name
    code_system: str | None = None


@dataclass(frozen=True, slots=True)
class CodeHit:
    """A record that has the text as a code."""

    pack_id: str
    entity_id: str
    system: str


@dataclass(frozen=True, slots=True)
class Scope:
    """What a call searches.

    Attributes:
        packs: The packs whose records can match.
        country: The ISO code of the country that the call gives.
        countries: Those of every country that it names, also as a parent.
        exists: Keeps the records that the call searches at all.
        admits: Keeps the records that the filters of the call accept.
        successor: Gives the record that followed another by the date of the call.
        corrects: Whether misspelt names match.
        completes: Whether the start of a name matches.
        deadline: The monotonic time at which the search stops.
    """

    packs: frozenset[str]
    country: str | None = None
    countries: frozenset[str] = frozenset()
    exists: Callable[[str, list[str]], Iterable[str]] | None = None
    admits: Callable[[str, list[str]], Iterable[str]] | None = None
    successor: Callable[[str, str], str] | None = None
    corrects: bool = True
    completes: bool = True
    deadline: float | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    """What the text names.

    Attributes:
        matches: The one record, or those that fit equally.
        near: The closest records, when none fits.
        needs_country: Whether the matches share a name that needs its country.
    """

    matches: tuple[Match, ...] = ()
    near: tuple[Match, ...] = ()
    needs_country: bool = False


@dataclass(frozen=True, slots=True)
class _Reading:
    """One way to read the text.

    The words are the name, each set of areas must hold the record, and the words of
    a bracket must be another name of it.
    """

    words: list[str]
    areas: list[set[int]] = field(default_factory=list)
    also: list[str] = field(default_factory=list)
    corrections: tuple[Correction, ...] = ()
    was_known: bool = False  # the corrected word is in the catalogue as it is
    price: float = 0.0  # of a word of the text that is left out


class _Hit(NamedTuple):
    row: int
    class_: str
    missing: list[str]
    completed: str = ""


@cache
def _read_facts() -> dict[str, frozenset[tuple[str, str]]]:
    """Return what is listed of each text: the kind of fact, and its country."""
    listed: dict[str, dict[str, list[str]]] = load_data("facts.json")
    facts: dict[str, set[tuple[str, str]]] = {}
    for kind, by_country in listed.items():
        for country, texts in by_country.items():
            for text in texts:
                facts.setdefault(" ".join(split_words(text)), set()).add(
                    (kind, country)
                )
    return {text: frozenset(kinds) for text, kinds in facts.items()}


class NameMatcher:
    """Finds the record that a text names in a catalogue."""

    def __init__(self, catalogue: Catalogue) -> None:
        self._catalogue = catalogue
        self._facts = _read_facts()
        self._shared_names = self._read_shared_names()

    def _read_shared_names(self) -> frozenset[int]:
        """Return the national bodies with a name that other countries give theirs."""
        catalogue = self._catalogue
        return frozenset(
            record
            for text, kinds in self._facts.items()
            for kind, country in kinds
            if kind == "needs_country"
            for class_ in _NATIONAL_CLASSES
            for row in catalogue.rows(
                "bag", class_, *sorted(content(text.split(), class_))
            )
            for record in (catalogue.owner(row)[0],)
            if catalogue.home(record) == country and catalogue.rules(record).national
        )

    def find(self, text: str, scope: Scope, codes: Iterable[CodeHit] = ()) -> Decision:
        """Decide what *text* names among the records of *scope*."""
        words = split_words(text)
        if not words:
            return Decision()
        named = self._by_code(codes, text)
        readings = list(self._readings(text, words))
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
            if corrected:
                todo = (c for reading in readings for c in self._corrected(reading))
            else:
                todo = iter(readings)
            tried = ((reading, hit) for reading in todo for hit in search(reading))
            found = self._compare(tried, text, scope, named)
            named = []
            if decided := self._choose(found, text, scope):
                return decided
            refused += found
            if search != self._whole:
                continue
            if corrected:
                tried = (
                    pair for reading in readings for pair in self._one_off(reading)
                )
                found = self._compare(tried, text, scope)
                if decided := self._choose(found, text, scope):
                    return decided
            elif any(not m.with_area and not m.stops_early for m in found) or (
                not scope.countries and self._has_other_meaning(words)
            ):
                break
        return self._refuse(refused)

    def _by_code(self, codes: Iterable[CodeHit], text: str) -> list[Match]:
        return [
            Match(
                record,
                hit.pack_id,
                hit.entity_id,
                text,
                is_exact=True,
                is_own=self._catalogue.has_own(record),
                code_system=hit.system,
            )
            for hit in codes
            for record in self._catalogue.records(hit.entity_id, hit.pack_id)
        ]

    # Reading the text

    def _readings(self, text: str, words: list[str]) -> Iterator[_Reading]:
        yield _Reading(words)
        if words[0] == "south" and text[:2].casefold() in ("s.", "s "):
            yield _Reading(["st", *words[1:]])
        if (unmarked := without_closing_marks(text)) != text and split_words(unmarked):
            yield _Reading(split_words(unmarked))
        if len(words) > 2 and words[-1].isdigit() and len(words[-1]) == 1:
            # The number of a footnote.
            yield _Reading(words[:-1], price=_PRICES["type_unsaid"])
        if len(words) > 1 and words[-1] in LEGAL_FAMILY:
            yield _Reading(words[:-1], price=_PRICES["type_unsaid"])
        bracket = BRACKET.search(text)
        if parts := name_and_short_name(text):
            yield _Reading(split_words(parts[0]), also=split_words(parts[1]))
        elif bracket:
            rest = split_words(f"{text[: bracket.start()]} {text[bracket.end() :]}")
            if rest:
                yield _Reading(rest, also=split_words(bracket[1]))
        last = words[-1]
        if len(words) > 1 and len(last) > 3 and last not in LEGAL_FAMILY:
            full = [form for form in LEGAL_FAMILY if form.startswith(last)]
            if full:
                yield _Reading([*words[:-1], min(full)])
        codes = text.rsplit(maxsplit=1)[-1].isupper() or text.islower()
        for i in range(max(1, len(words) - _MAX_AREA_WORDS), len(words)):
            for areas in self._chains(words[i:], codes):
                yield _Reading(words[:i], areas)
        for i in range(1, min(_MAX_LEADING_COUNTRY + 1, len(words))):
            countries = {
                record
                for record in self._catalogue.areas(words[:i])
                if self._catalogue.rules(record).name == COUNTRY_TYPE
            }
            if countries:
                yield _Reading(words[i:], [countries])

    def _chains(self, words: list[str], codes: bool) -> Iterator[list[set[int]]]:
        """Yield the ways to read *words* as an area, or as one in a larger one."""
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
            kind == "word" or kind.startswith("other")
            for kind, _ in self._facts.get(word, ())
        )

    def _has_other_meaning(self, words: list[str]) -> bool:
        """Whether the whole text is listed as a word, person or place.

        A catalogue with cities has the places itself.
        """
        kinds = {kind for kind, _ in self._facts.get(" ".join(words), ())}
        if self._catalogue.has_cities:
            kinds.discard("other_meaning/places")
        return any(kind.startswith("other_meaning") for kind in kinds)

    def _corrected(self, reading: _Reading) -> Iterator[_Reading]:
        """Yield the reading with each unknown word as one of the catalogue."""
        words, alone = reading.words, len(reading.words) == 1
        unknown = [
            i
            for i, word in enumerate(words)
            if len(word) > 1 + 2 * (alone and word.isascii())
            and word not in FUNCTION_WORDS
            and not word.isdigit()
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
            found = [
                Correction(words[i], word, distance)
                for distance, word in near
                if 0 < distance <= 2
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
                ][:1]
            options.append(found)
        was_known = alone and self._is_known(words[0])
        for chosen in itertools.islice(itertools.product(*options), _MAX_CORRECTIONS):
            meant = list(words)
            for i, correction in zip(unknown, chosen, strict=True):
                meant[i] = correction.meant
            yield replace(reading, words=meant, corrections=chosen, was_known=was_known)

    # Finding names

    def _whole(self, reading: _Reading) -> Iterator[_Hit]:
        """Yield the names with the same words, or the same letters run together."""
        run = "".join(reading.words)
        for class_ in CLASSES:
            body = sorted(content(reading.words, class_))
            rows = [
                *self._catalogue.rows("bag", class_, *body),
                *self._catalogue.rows("run", class_, run),
            ]
            for row in dict.fromkeys(rows):
                yield _Hit(row, class_, [])

    def _begun(self, reading: _Reading) -> Iterator[_Hit]:
        """Yield the longer names that begin with the text."""
        for class_ in CLASSES:
            body = content(reading.words, class_)
            for row in self._catalogue.rows("begins", class_, *body):
                yield _Hit(row, class_, self._content_of(row, class_)[len(body) :])
            last = body[-1]
            if len(body) < 2 or len(last) < 3 or last.isdigit():
                continue
            for row in self._catalogue.rows("begins", class_, *body[:-1]):
                word, *rest = self._content_of(row, class_)[len(body) - 1 :]
                if word != last and word.startswith(last):
                    yield _Hit(row, class_, rest, completed=word)

    def _one_off(self, reading: _Reading) -> Iterator[tuple[_Reading, _Hit]]:
        """Yield the names of three words or more that differ by a slip in one."""
        for class_ in CLASSES:
            body = content(reading.words, class_)
            if len(body) < 2:
                continue
            for i, typed in enumerate(body):
                rest = sorted(body[:i] + body[i + 1 :])
                known = self._is_known(typed)
                meant = _function_word_near(typed) if len(rest) > 1 else None
                for row in self._catalogue.rows("bag", class_, *rest) if meant else ():
                    yield (
                        self._one_word(reading, typed, str(meant), known),
                        _Hit(row, class_, []),
                    )
                for row in self._catalogue.rows("hole", class_, *rest):
                    left = list(self._content_of(row, class_))
                    for word in rest:
                        left.remove(word)
                    meant = left[0]
                    distance = OSA.distance(typed, meant)
                    if not distance or tells_apart(typed, meant):
                        continue
                    if distance <= 2 - known and len(meant) - distance > 1:
                        corrected = self._one_word(reading, typed, meant, known)
                        yield corrected, _Hit(row, class_, [])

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
        found = [
            *named,
            *(
                match
                for reading, hit in tried
                if (match := self._price(reading, hit, text, scope)) is not None
            ),
        ]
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
        pack_id = catalogue.pack(record)
        if pack_id not in scope.packs or kind in (NameKind.CODE, NameKind.AREA):
            return None
        name, own = catalogue.name(hit.row), catalogue.is_own(hit.row)
        corrections = reading.corrections
        capitals = text.removeprefix("the ").isupper()
        initials = name.removeprefix("the ").replace(".", "")
        if _is_short_capitals(initials) and not capitals and not own:
            if (
                corrections
                or len(initials) < 4
                or initials.casefold() != "".join(words)
            ):
                return None
            if self._is_ordinary(words[0]):
                return None
        if corrections and name.isupper() and len(name) < 7 and " " not in name:
            return None  # another letter makes other initials
        rules, home = catalogue.rules(record), catalogue.home(record)
        if hit.missing and rules.name == COUNTRY_TYPE:
            return None

        notes: list[str] = []
        price, slips, doubt = reading.price, 0.0, 0.0
        if price and not own:
            return None  # "Merck KGaA" is not "Merck"
        body = content(words, class_)
        fixed = {c.meant: c.distance for c in corrections}
        agree = float(sum(len(word) for word in body if word not in fixed))
        for typed, meant, distance in corrections:
            cost = bits_as_a_slip(typed, meant, distance, _PRICES)
            slips += cost
            new = bits_as_a_name(typed)
            if text.isupper() and len(words) == 1 and len(typed) < 7:
                new = min(new, _PRICES["initial"] * len(typed))
            known = reading.was_known + is_town_word(typed)
            doubt += new - cost - known * _PRICES["known_word"]
            notes.append(f"{typed!r} is read as {meant!r}")
        if corrections:
            fame = _PRICES["fame"] * catalogue.prominence(record)
            doubt += rules.lead + (fame if rules.is_place else 0)
            doubt += min(agree * _PRICES["other_letters"], _PRICES["most_help"])
        agree += sum(len(word) - distance for word, distance in fixed.items())
        if hit.completed:
            price += _PRICES["cut"]
            notes.append(f"{body[-1]!r} is the start of {hit.completed!r}")
        placed = scope.countries or reading.areas
        missing = hit.missing
        if missing and rules.class_ not in ("country", "place"):
            described = _DESCRIPTION.search(name)
            if described and len(
                content(split_words(name[: described.start()]), class_)
            ) <= len(body):
                price += _PRICES["type_unsaid"]
                notes.append(f"the name also has {' '.join(missing)!r}")
                missing = []
        if missing and not (placed and catalogue.names_country(missing, home)):
            price += (
                _PRICES["own_missing_word"]
                if own
                else sum(self._price_of_missing(word, body, class_) for word in missing)
            )
            notes.append(f"the name also has {' '.join(missing)!r}")

        theirs = split_words(name)
        their_body = content(theirs, class_)
        is_whole = not missing
        if body != their_body[: len(body)] and sorted(body) == sorted(their_body):
            is_whole = False
            if not (_BREAK.search(text + name) and _is_turned(body, their_body)):
                price += _PRICES["order"]
                notes.append("the words have another order")
        light = LIGHT_WORDS[class_] - FUNCTION_WORDS
        mine, other = ({w for w in side if w in light} for side in (words, theirs))
        if class_ == "country":
            price += _PRICES["missing_word"] * len(other - mine)
        price += _PRICES["missing_word"] * len(labels(text) - {*theirs})
        if mine and other and not mine & other and not _share_form(mine, other):
            price += _PRICES["type_word"]
            notes.append(
                f"{' '.join(sorted(mine))!r} is not {' '.join(sorted(other))!r}"
            )
        if (rules.is_place or class_ == "country") and bool(mine) != bool(other):
            price += _PRICES["type_unsaid"]
        if _MARK.search(text) and _plain(name) != _plain(text):
            price += _PRICES["type_unsaid"]  # "C#" is not "C++"

        stops = _stops_early(words, text) and theirs[-1] != words[-1]
        if stops:
            price += _PRICES["missing_word"]
            notes.append("the text stops in the middle")
        small = 0 if class_ == "country" else _letters_of_function_words(words, theirs)
        refusal = None
        if not all(self._is_in(record, area, words, text) for area in reading.areas):
            refusal = Refusal.OTHER_AREA
        elif reading.also and not self._is_also(record, reading):
            refusal = Refusal.OTHER_NAME_IN_BRACKETS
        elif (
            corrections and doubt - price + own * _PRICES["own_bits"] < _PRICES["bits"]
        ):
            refusal = Refusal.NAME_OF_ITS_OWN
        elif price + small > agree or (stops and not hit.missing):
            refusal = Refusal.TOO_DIFFERENT
        elif (
            rules.national
            and home
            and not own
            and not (reading.areas or home in scope.countries)
            and not self._identifies(
                [hit.completed if hit.completed and w == body[-1] else w for w in words]
                if hit.missing
                else theirs,
                record,
                text,
                is_whole=is_whole,
            )
        ):
            refusal = Refusal.NEEDS_COUNTRY
        return Match(
            record,
            pack_id,
            catalogue.entity_id(record),
            name,
            price=price + slips,
            agree=agree + slips,
            notes=tuple(notes),
            corrections=corrections,
            refusal=refusal,
            with_area=bool(reading.areas),
            is_exact=not price and not corrections and _said(words) == _said(theirs),
            is_partial=bool(missing),
            is_own=own,
            stops_early=stops,
            lacks_accents=accents(text) != accents(name),
        )

    def _is_repeat(self, record: int, text: str, words: list[str]) -> bool:
        """Whether the text has the country in *words* twice, or also its code."""
        rest = Counter(split_words(text)) - Counter(words)
        if [*rest] == [(self._catalogue.home(record) or "").casefold()]:
            return True
        return ({*words} ^ {*rest}) <= LIGHT_WORDS["country"] | FUNCTION_WORDS

    def _countries_of(self, records: Iterable[int]) -> set[int]:
        rules = self._catalogue.rules
        return {one for one in records if rules(one).name == COUNTRY_TYPE}

    def _is_in(self, record: int, area: set[int], words: list[str], text: str) -> bool:
        """Whether *area* holds the record, or is another name of it.

        A country is in another only if the data say so, as with Macao.
        """
        if self._countries_of([record]) and (named := self._countries_of(area)):
            if record not in named:
                return self._catalogue.has_parent(record, named)
            # "Gambia, The Gambia" and "Kenya KEN", and not "Korea, South Korea".
            return len(named) == 1 and self._is_repeat(record, text, words)
        return record in area or self._catalogue.is_inside(record, area)

    def _price_of_missing(self, word: str, body: list[str], class_: str) -> float:
        """Return the price of a word left out.

        What companies add to a name of their own, such as "Technologies", is cheap.
        """
        common = self._catalogue.word_use(word).follows >= _PRICES["common_start"]
        if class_ == "company" and common:
            if not any(is_town_word(w) or self._is_ordinary(w) for w in body):
                return _PRICES["descriptor"]
        return _PRICES["missing_word"]

    def _is_also(self, record: int, reading: _Reading) -> bool:
        """Whether the bracket holds the initials of the name or another name."""
        if is_initials_of("".join(reading.also), reading.words):
            return True
        class_ = self._catalogue.rules(record).class_
        if {*reading.also} in ({*reading.words}, {"country"} & {class_}):
            return True
        return self._has_name(record, reading.also)

    def _has_name(self, record: int, words: list[str]) -> bool:
        return any(
            self._catalogue.owner(row)[0] == record
            for class_ in CLASSES
            for row in self._catalogue.rows(
                "bag", class_, *sorted(content(words, class_))
            )
        )

    def _identifies(
        self, words: list[str], record: int, text: str, *, is_whole: bool
    ) -> bool:
        """Whether a name of a national body identifies it without its country.

        If one of its names needs the country, so do its translations. Initials do not.
        """
        home = self._catalogue.home(record)
        facts = self._facts.get(" ".join(words), frozenset())
        listed = {
            kind
            for kind, country in facts
            if country == home or kind == "needs_country"
        }
        if "identifies_alone" in listed:
            return True
        if "needs_country" in listed:
            return False
        if any(
            self._has_name(record, split_words(initials))
            for initials in _INITIALS_IN_BRACKETS.findall(text)
        ):
            return True
        if is_whole and (len(words) == 1 or record not in self._shared_names):
            return True
        parts = (
            words[i:j]
            for i in range(len(words))
            for j in range(i + 1, min(len(words), i + 4) + 1)
        )
        if any(self._catalogue.names_country(part, home) for part in parts):
            return True
        return any(
            self._catalogue.word_use(word).national == 1
            and self._catalogue.begins_like_country(word, home)
            for word in words
            if word not in FUNCTION_WORDS
        )

    # The decision

    def _choose(self, found: list[Match], text: str, scope: Scope) -> Decision | None:
        """Return the record that fits best, those that fit equally, or None."""
        catalogue = self._catalogue
        fitting = [match for match in found if match.refusal is None]
        if not fitting:
            return None
        if catalogue.rules(fitting[0].record).national:
            fitting += [m for m in found if m.refusal is Refusal.NEEDS_COUNTRY]
        best: dict[int, Match] = {}
        for match in sorted(
            fitting, key=lambda match: (match.price, match.lacks_accents)
        ):
            best.setdefault(match.record, match)
        most = next(iter(best.values())).price + _PRICES["margin"]
        best = {r: m for r, m in best.items() if m.price <= most}
        if scope.country:
            near = {r: m for r, m in best.items() if catalogue.home(r) == scope.country}
            best = near or best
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
        closest = min(_likeness(text, match) for match in best.values())
        best = {r: m for r, m in best.items() if _likeness(text, m) == closest}
        matches = list(best.values())
        if len({match.corrections for match in matches}) == 1:
            matches = self._most_prominent(matches)
        return Decision(matches=tuple(matches))

    def _most_prominent(self, matches: list[Match]) -> list[Match]:
        catalogue = self._catalogue
        rank = max(catalogue.rules(match.record).rank for match in matches)
        matches = [
            match
            for match in matches
            if match.is_own or catalogue.rules(match.record).rank == rank
        ]
        matches.sort(key=lambda match: -catalogue.prominence(match.record))
        rules = [catalogue.rules(match.record) for match in matches]
        if not all(r.is_place for r in rules) and not all(r.is_region for r in rules):
            records = {match.record for match in matches}
            whole = [
                match
                for match in matches
                if not catalogue.is_inside(match.record, records - {match.record})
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

    def _refuse(self, refused: list[Match]) -> Decision:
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
        return Decision(near=_one_each(ranked))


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


def _is_short_capitals(name: str) -> bool:
    return len(name) <= _SHORT and name.isupper() and name.isascii()


def _stops_early(words: list[str], text: str) -> bool:
    """Whether the text ends where a name goes on, as in "Asia and the"."""
    if _HANGING.search(text):
        return True
    last = next((word for word in reversed(words) if word != "the"), "the")
    return last in FUNCTION_WORDS - {"the"} and not _BREAK.search(text)


def _likeness(text: str, match: Match) -> int:
    """Return how closely a text is written like the name, 0 for the same."""
    if match.lacks_accents:
        return 4
    same = (
        str.casefold,
        _plain,
        lambda value: " ".join(split_words(value)),
    )
    return next((i for i, form in enumerate(same) if form(text) == form(match.name)), 3)


def _plain(text: str) -> str:
    return text.replace(".", "").strip().casefold()
