"""The indexes of every store of a resolver, read as one catalogue."""

from __future__ import annotations

import itertools
import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence, Set
from functools import cached_property, lru_cache
from typing import Final, NamedTuple

from resolvekit._core.matching.index import (
    CLASS_OF_TYPE,
    COUNTRY_TYPE,
    MAIN,
    NATIONAL_TYPES,
    OWN,
    NameKind,
    Segment,
    spellings,
)
from resolvekit._core.matching.spelling import shortened_starts
from resolvekit._core.matching.words import (
    CLASSES,
    content,
    key_of,
    kilometres,
    load_data,
    split_words,
)

_KNOWLEDGE: Final = load_data("knowledge.json")
_RANKS: Final[dict[str, int]] = _KNOWLEDGE["rank_of_type"]
_LEADS: Final[dict[str, float]] = _KNOWLEDGE["lead_of_type"]
CITY_TYPE: Final[str] = _KNOWLEDGE["city_type"]
_CONTINENT_TYPE: Final[str] = _KNOWLEDGE["continent_type"]
_REGION_TYPES: Final = frozenset(_KNOWLEDGE["region_types"])


class TypeRules(NamedTuple):
    """How records of a type are named and compared."""

    name: str
    class_: str
    rank: int
    lead: float
    national: bool

    @classmethod
    def of(cls, name: str) -> TypeRules:
        return cls(
            name=name,
            class_=CLASS_OF_TYPE.get(name, "other"),
            rank=_RANKS.get(name, _KNOWLEDGE["rank_of_other_types"]),
            lead=_LEADS.get(name, 0),
            national=name in NATIONAL_TYPES,
        )

    @property
    def is_region(self) -> bool:
        return self.name in _REGION_TYPES

    @property
    def is_place(self) -> bool:
        return self.class_ == "place"

    @property
    def is_area(self) -> bool:
        """Whether a name after a comma can be one of these."""
        if self.is_place:
            return self.name != CITY_TYPE
        return self.name in (COUNTRY_TYPE, _CONTINENT_TYPE) or self.is_region


class WordUse(NamedTuple):
    """Where the names of the catalogue have a word."""

    known: bool
    only_added: bool  # no name has it that was there before the caller added some
    names: int
    follows: int
    national: int


class Catalogue:
    """Reads names and records of several segments by one number for each.

    Args:
        segments: The index of each store, with the pack that it belongs to. A later
            segment of a pack replaces the records of an earlier one and adds to
            their names.
    """

    def __init__(self, segments: Sequence[tuple[str, Segment]]) -> None:
        self._segments = [segment for _, segment in segments]
        self._packs = [pack for pack, _ in segments]
        # Whether the caller added every record of a segment to a pack.
        self._is_added = [
            pack in self._packs[:i] and len(segment.arrays["own"]) == len(segment)
            for i, (pack, segment) in enumerate(segments)
        ]
        self._records = list(itertools.accumulate(map(len, self._segments), initial=0))
        rows = (len(segment.arrays["row"]) for segment in self._segments)
        self._rows = list(itertools.accumulate(rows, initial=0))
        self._rules = [[TypeRules.of(name) for name in s.types] for s in self._segments]
        self.has_cities = any(CITY_TYPE in s.types for s in self._segments)
        self._replaced = self._replacements()
        self._older: dict[int, list[int]] = defaultdict(list)
        for old, new in self._replaced.items():
            self._older[new].append(old)
        self._with_own = {
            self._current(self._records[i] + at)
            for i, segment in enumerate(self._segments)
            for at in segment.arrays["own"]
        }
        self._word_use = lru_cache(maxsize=4096)(self._read_word_use)
        self._areas = lru_cache(maxsize=4096)(self._read_areas)
        self._keys = [
            (first, segment.arrays["key"], segment.arrays["key_to"])
            for first, segment in zip(self._rows, self._segments, strict=False)
        ]
        self._country_starts = lru_cache(maxsize=None)(self._read_country_starts)

    def _replacements(self) -> dict[int, int]:
        """Return the newest record of each one that a later segment of its pack has."""
        found: dict[int, int] = {}
        for later, pack in enumerate(self._packs):
            new = self._segments[later]
            for i in range(later):
                if self._packs[i] != pack:
                    continue
                old = self._segments[i]
                few, many = sorted((old, new), key=len)
                shared = {*few.arrays["id_key"]}.intersection(many.arrays["id_key"])
                for key in shared:
                    for one in old.records(key):
                        for other in new.records(key):
                            found[self._records[i] + one] = self._records[later] + other
        return found

    # Records

    def _at(self, starts: list[int], number: int) -> tuple[Segment, int, int]:
        """Return the segment of a number, its place, and the number in it."""
        i = bisect_right(starts, number) - 1
        return self._segments[i], i, number - starts[i]

    def entity_id(self, record: int) -> str:
        segment, _, at = self._at(self._records, record)
        return segment.text("id", at)

    def pack(self, record: int) -> str:
        return self._packs[self._at(self._records, record)[1]]

    def has_own(self, record: int) -> bool:
        """Whether the record has a name that the caller gave it."""
        return record in self._with_own

    def rules(self, record: int) -> TypeRules:
        segment, i, at = self._at(self._records, record)
        return self._rules[i][segment.arrays["type"][at]]

    def home(self, record: int) -> str:
        """Return the ISO code of the record's country, or an empty text."""
        segment, _, at = self._at(self._records, record)
        return bytes(segment.arrays["home"][3 * at : 3 * at + 3]).decode().strip()

    def prominence(self, record: int) -> float:
        segment, _, at = self._at(self._records, record)
        return segment.arrays["prominence"][at]

    def distance(self, one: int, other: int) -> float:
        """Return the kilometres between two records, or NaN if one has no place."""
        here, there = self._place(one), self._place(other)
        if math.isnan(here[0]) or math.isnan(there[0]):
            return math.nan
        return kilometres(*here, *there)

    def _place(self, record: int) -> tuple[float, float]:
        segment, _, at = self._at(self._records, record)
        return segment.arrays["lat"][at], segment.arrays["lon"][at]

    def records(self, entity_id: str, pack: str | None = None) -> list[int]:
        return self._records_of(key_of("id", entity_id), pack)

    def _records_of(self, key: int, pack: str | None = None) -> list[int]:
        return list(
            dict.fromkeys(
                self._current(self._records[i] + at)
                for i, segment in enumerate(self._segments)
                if pack is None or self._packs[i] == pack
                for at in segment.records(key)
            )
        )

    def _current(self, record: int) -> int:
        return self._replaced.get(record, record)

    def _parents(self, record: int) -> list[int]:
        keys = self._parent_keys(record)
        return [parent for key in keys for parent in self._records_of(key)]

    def _parent_keys(self, record: int) -> Iterator[int]:
        for one in (record, *self._older.get(record, ())):
            segment, _, at = self._at(self._records, one)
            ends = segment.arrays["parent_at"]
            yield from segment.arrays["parent"][ends[at] : ends[at + 1]]

    def is_inside(self, record: int, areas: Set[int]) -> bool:
        """Whether the relations place the record in one of the areas."""
        home = self.home(record)
        for area in areas:
            if (
                area != record
                and self.rules(area).name == COUNTRY_TYPE
                and self.home(area) == home
            ):
                return True
        return self.has_parent(record, areas)

    def leads_to(self, record: int, ids: Iterable[str]) -> bool:
        """Whether the relations of the record lead to an ID, also one of no record."""
        keys = {key_of("id", entity_id) for entity_id in ids}
        todo, seen = [record], {record}
        while todo:
            one = todo.pop()
            if not keys.isdisjoint(self._parent_keys(one)):
                return True
            new = [parent for parent in self._parents(one) if parent not in seen]
            seen.update(new)
            todo += new
        return False

    def has_parent(self, record: int, areas: Set[int]) -> bool:
        """Whether the relations of the record lead to one of the areas."""
        seen: set[int] = set()
        todo = self._parents(record)
        while todo:
            parent = todo.pop()
            if parent in areas:
                return True
            if parent not in seen:
                seen.add(parent)
                todo += self._parents(parent)
        return False

    # Names

    def rows(self, *parts: str) -> list[int]:
        """Return the names filed under *parts*."""
        key, found = key_of(*parts), []
        for first, keys, to in self._keys:
            at, end = bisect_left(keys, key), len(keys)
            while at < end and keys[at] == key:
                found.append(first + to[at])
                at += 1
        return found

    def named(
        self, table: str, bodies: Mapping[str, Sequence[str]]
    ) -> Iterator[tuple[int, str]]:
        """Yield the names filed in *table* under the words of their class.

        Args:
            table: The index to read, such as "bag".
            bodies: The words to look for in the names of each class.
        """
        classes: dict[tuple[str, ...], list[str]] = {}
        for class_, body in bodies.items():
            classes.setdefault(tuple(body), []).append(class_)
        for body, same in classes.items():
            for row in self.rows(table, *body):
                class_ = self.rules(self.owner(row)[0]).class_
                if class_ in same:
                    yield row, class_

    def bag(
        self, words: Sequence[str], classes: Iterable[str] = CLASSES
    ) -> Iterator[tuple[int, str]]:
        """Yield the names that have the same telling words in any order."""
        bodies = {class_: sorted(content(words, class_)) for class_ in classes}
        return self.named("bag", bodies)

    def owner(self, row: int) -> tuple[int, NameKind]:
        """Return the record of a name and the kind of the name."""
        segment, i, at = self._at(self._rows, row)
        record, kind = segment.arrays["row"][at], segment.arrays["kind"][at]
        return self._current(self._records[i] + record), NameKind(kind % OWN)

    def is_own(self, row: int) -> bool:
        """Whether the caller gave the record this name."""
        segment, _, at = self._at(self._rows, row)
        return bool(segment.arrays["kind"][at] & OWN)

    def is_main(self, row: int) -> bool:
        """Whether this is the canonical name of the record."""
        segment, _, at = self._at(self._rows, row)
        return bool(segment.arrays["kind"][at] & MAIN)

    def name(self, row: int) -> str:
        segment, _, at = self._at(self._rows, row)
        return segment.text("name", at)

    def is_shortened(self, row: int) -> bool:
        """Whether the name is a longer one without its initials in brackets.

        "Small Island Developing States (SIDS)" is also filed without "(SIDS)", and with
        the spaces around it.
        """
        name = self.name(row)
        return name != " ".join(name.split()) and any(
            name in itertools.islice(spellings(longer), 1, 2)
            for longer in self.names_of(self.owner(row)[0])
        )

    def names_of(self, record: int) -> Iterator[str]:
        """Yield the names of a record."""
        for one in (record, *self._older.get(record, ())):
            segment, _, at = self._at(self._records, one)
            owners = segment.arrays["row"]  # in order, as the names are filed by record
            for row in range(bisect_left(owners, at), bisect_right(owners, at)):
                yield segment.text("name", row)

    # Words

    def near_words(self, word: str) -> set[str]:
        """Return the words of names that can be two slips from *word*, and others."""
        keys = [key_of("del", start) >> 32 for start in shortened_starts(word)]
        return {
            segment.text("word", at)
            for segment in self._segments
            for at in segment.near_words(keys)
        }

    def rows_with(self, word: str) -> list[int]:
        """Return the names that have a word."""
        return [
            self._rows[i] + row
            for i, segment in enumerate(self._segments)
            for row in segment.rows_with(word)
        ]

    def telling(self, word: str) -> float:
        """Return the bits that a word says of which name it is from."""
        return math.log2((self._rows[-1] + 1) / (self.word_use(word).names + 0.5))

    def word_use(self, word: str) -> WordUse:
        return self._word_use(word)

    def _read_word_use(self, word: str) -> WordUse:
        key = key_of("word", word)
        found = [(i, at) for i, s in enumerate(self._segments) for at in s.find(key)]
        hits = [(self._segments[i].arrays, at) for i, at in found]
        return WordUse(
            known=bool(hits),
            only_added=all(self._is_added[i] for i, _ in found),
            names=sum(
                arrays["with_word_at"][at + 1] - arrays["with_word_at"][at]
                for arrays, at in hits
            ),
            follows=sum(arrays["word_follows"][at] for arrays, at in hits),
            national=max((a["word_national"][at] for a, at in hits), default=0),
        )

    # Countries

    def areas(self, words: Sequence[str], *, codes: bool = True) -> frozenset[int]:
        """Return the countries and regions with *words* as a name, or also as a code."""
        return self._areas(tuple(words), codes)

    def _read_areas(self, words: tuple[str, ...], codes: bool) -> frozenset[int]:
        rows = self.bag(words, ("place", "country", "other"))
        found = [self.owner(row) for row, _ in rows]
        owners = {r for r, kind in found if codes or kind is not NameKind.CODE}
        if codes:
            owners |= {self.owner(row)[0] for row in self.rows("area", *words)}
        return frozenset(record for record in owners if self.rules(record).is_area)

    def names_country(self, words: list[str], home: str) -> bool:
        """Whether *words* name the country with the ISO code *home*."""
        rows = self.bag(words, ("country",))
        return any(self.home(self.owner(row)[0]) == home for row, _ in rows)

    def begins_like_country(self, word: str, home: str) -> bool:
        """Whether *word* begins like a name of the country, as "Swedish" does."""
        return word[:3] in self._country_starts(home)

    def _read_country_starts(self, home: str) -> frozenset[str]:
        """Return how the long words in the names of a country begin."""
        return frozenset(
            word[:3]
            for row in self._country_rows.get(home, ())
            if self.owner(row)[1] in (NameKind.NAME, NameKind.WHOLE)
            for word in split_words(self.name(row))
            if len(word) > 3
        )

    @cached_property
    def _country_rows(self) -> dict[str, list[int]]:
        """The names of each country, by its ISO code."""
        found: dict[str, list[int]] = {}
        for i, segment in enumerate(self._segments):
            for row in segment.arrays["country"]:
                record, _ = self.owner(self._rows[i] + row)
                found.setdefault(self.home(record), []).append(self._rows[i] + row)
        return found
