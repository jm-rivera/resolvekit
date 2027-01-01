"""The indexes of every store of a resolver, read as one catalogue."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from functools import lru_cache
from typing import Final, NamedTuple

import numpy as np

from resolvekit._core.matching.index import (
    CLASS_OF_TYPE,
    COUNTRY_TYPE,
    NATIONAL_TYPES,
    NameKind,
    Segment,
)
from resolvekit._core.matching.spelling import shortened_starts
from resolvekit._core.matching.words import (
    content,
    key_of,
    kilometres,
    load_data,
    split_words,
)

_KNOWLEDGE: Final = load_data("knowledge.json")
_RANKS: Final[dict[str, int]] = _KNOWLEDGE["rank_of_type"]
_LEADS: Final[dict[str, float]] = _KNOWLEDGE["lead_of_type"]
CITY_TYPE: Final = "geo.city"
_REGION_TYPES: Final = frozenset({"geo.region", "geo.subregion"})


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
        return self.name == COUNTRY_TYPE or (self.is_place and self.name != CITY_TYPE)


class WordUse(NamedTuple):
    """Where the names of the catalogue have a word."""

    known: bool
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
        self._records = np.cumsum([0, *(len(s.arrays["type"]) for s in self._segments)])
        self._rows = np.cumsum([0, *(len(s.arrays["row"]) for s in self._segments)])
        names = dict.fromkeys(name for s in self._segments for name in s.types)
        number = {name: at for at, name in enumerate(names)}
        self._rules = [TypeRules.of(name) for name in names]
        self._type = np.concatenate(
            [
                np.array([number[name] for name in s.types] or [0])[s.arrays["type"]]
                for s in self._segments
            ]
        )
        self._place = np.concatenate([s.arrays["place"] for s in self._segments])
        self._home = np.concatenate([s.arrays["home"] for s in self._segments])
        self.has_cities = CITY_TYPE in names
        self._replaced = self._replacements()
        self._with_own = {
            self._current(int(self._records[i]) + int(at))
            for i, segment in enumerate(self._segments)
            for at in segment.arrays["row"][segment.arrays["row"][:, 2] > 0, 0]
        }
        self._word_use = lru_cache(maxsize=4096)(self._read_word_use)
        self._country_starts = self._read_country_starts()

    def _replacements(self) -> dict[int, int]:
        """Return the newer record of each one that a later segment of its pack has."""
        found: dict[int, int] = {}
        for later, pack in enumerate(self._packs):
            earlier = [i for i in range(later) if self._packs[i] == pack]
            if not earlier:
                continue
            for at in range(len(self._segments[later].arrays["type"])):
                key = key_of("id", self._segments[later].text("id", at))
                new = int(self._records[later]) + at
                for i in earlier:
                    for old in self._segments[i].find(key):
                        found[int(self._records[i]) + old] = new
        return {old: found.get(new, new) for old, new in found.items()}

    # Records

    def _at(self, starts: np.ndarray, number: int) -> tuple[int, int]:
        segment = int(starts.searchsorted(number, side="right")) - 1
        return segment, number - int(starts[segment])

    def entity_id(self, record: int) -> str:
        segment, at = self._at(self._records, record)
        return self._segments[segment].text("id", at)

    def pack(self, record: int) -> str:
        return self._packs[self._at(self._records, record)[0]]

    def has_own(self, record: int) -> bool:
        """Whether the record has a name that the caller gave it."""
        return record in self._with_own

    def rules(self, record: int) -> TypeRules:
        return self._rules[self._type[record]]

    def home(self, record: int) -> str:
        """Return the ISO code of the record's country, or an empty text."""
        return str(self._home[record])

    def prominence(self, record: int) -> float:
        return float(self._place[record][0])

    def distance(self, one: int, other: int) -> float:
        """Return the kilometres between two records, or NaN if one has no place."""
        here, there = self._place[one].tolist(), self._place[other].tolist()
        if math.isnan(here[1]) or math.isnan(there[1]):
            return math.nan
        return kilometres(here[1], here[2], there[1], there[2])

    def records(self, entity_id: str, pack: str | None = None) -> list[int]:
        return self._records_of(key_of("id", entity_id), pack)

    def _records_of(self, key: int, pack: str | None = None) -> list[int]:
        return list(
            dict.fromkeys(
                self._current(int(self._records[i]) + at)
                for i, segment in enumerate(self._segments)
                if pack is None or self._packs[i] == pack
                for at in segment.find(key)
            )
        )

    def _current(self, record: int) -> int:
        return self._replaced.get(record, record)

    def _parents(self, record: int) -> list[int]:
        segment, at = self._at(self._records, record)
        arrays = self._segments[segment].arrays
        ends = arrays["parent_at"]
        keys = arrays["parent"][ends[at] : ends[at + 1]].tolist()
        return [parent for key in keys for parent in self._records_of(key)]

    def is_inside(self, record: int, areas: set[int]) -> bool:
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

    def has_parent(self, record: int, areas: set[int]) -> bool:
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
        key = key_of(*parts)
        return [
            int(self._rows[i]) + row
            for i, segment in enumerate(self._segments)
            for row in segment.find(key)
        ]

    def owner(self, row: int) -> tuple[int, NameKind]:
        """Return the record of a name and the kind of the name."""
        segment, at = self._at(self._rows, row)
        record, kind, _ = self._segments[segment].arrays["row"][at].tolist()
        return self._current(int(self._records[segment]) + record), NameKind(kind)

    def is_own(self, row: int) -> bool:
        """Whether the caller gave the record this name."""
        segment, at = self._at(self._rows, row)
        return bool(self._segments[segment].arrays["row"][at][2])

    def name(self, row: int) -> str:
        segment, at = self._at(self._rows, row)
        return self._segments[segment].text("name", at)

    # Words

    def near_words(self, word: str) -> set[str]:
        """Return the words of names that can be two slips from *word*, and others."""
        keys = [key_of("del", start) >> 32 for start in shortened_starts(word)]
        return {
            segment.text("word", at)
            for segment in self._segments
            for at in segment.near_words(keys)
        }

    def word_use(self, word: str) -> WordUse:
        return self._word_use(word)

    def _read_word_use(self, word: str) -> WordUse:
        key = key_of("word", word)
        hits = [(s.arrays, at) for s in self._segments for at in s.find(key)]
        return WordUse(
            known=bool(hits),
            follows=sum(int(arrays["word_follows"][at]) for arrays, at in hits),
            national=max((int(a["word_national"][at]) for a, at in hits), default=0),
        )

    # Countries

    def areas(self, words: list[str], *, codes: bool = True) -> set[int]:
        """Return the countries and regions with *words* as a name, or also as a code."""
        rows = [
            row
            for class_ in ("place", "country")
            for row in self.rows("bag", class_, *sorted(content(words, class_)))
        ]
        found = [self.owner(row) for row in dict.fromkeys(rows)]
        owners = {r for r, kind in found if codes or kind is not NameKind.CODE}
        if codes:
            owners |= {self.owner(row)[0] for row in self.rows("area", *words)}
        return {record for record in owners if self.rules(record).is_area}

    def names_country(self, words: list[str], home: str) -> bool:
        """Whether *words* name the country with the ISO code *home*."""
        rows = self.rows("bag", "country", *sorted(content(words, "country")))
        owners = {self.owner(row)[0] for row in rows}
        return any(self.home(record) == home for record in owners)

    def begins_like_country(self, word: str, home: str) -> bool:
        """Whether *word* begins like a name of the country, as "Swedish" does."""
        return word[:3] in self._country_starts.get(home, ())

    def _read_country_starts(self) -> dict[str, set[str]]:
        starts: dict[str, set[str]] = {}
        for row in self._country_rows():
            record, kind = self.owner(row)
            if kind in (NameKind.NAME, NameKind.WHOLE):
                starts.setdefault(self.home(record), set()).update(
                    word[:3] for word in split_words(self.name(row)) if len(word) > 3
                )
        return starts

    def _country_rows(self) -> Iterable[int]:
        for i, segment in enumerate(self._segments):
            if COUNTRY_TYPE not in segment.types or not len(segment.arrays["row"]):
                continue
            country = segment.arrays["type"] == segment.types.index(COUNTRY_TYPE)
            rows = np.flatnonzero(country[segment.arrays["row"][:, 0]])
            yield from (rows + int(self._rows[i])).tolist()
