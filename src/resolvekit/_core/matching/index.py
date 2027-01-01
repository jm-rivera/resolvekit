"""The index of names: a few hashed keys for each name, in flat arrays."""

from __future__ import annotations

import hashlib
import json
import math
import mmap
import sys
import zlib
from array import array
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from itertools import accumulate
from pathlib import Path
from typing import Any, Final, NamedTuple

from resolvekit._core.matching.spelling import shortened_starts
from resolvekit._core.matching.words import (
    BRACKET,
    beginning,
    content,
    is_initials_of,
    key_of,
    kilometres,
    load_data,
    run_together,
    split_words,
)
from resolvekit._core.model.entity import EntityRecord
from resolvekit._core.util.iso_codes import iso2_to_iso3

_KNOWLEDGE: Final = load_data("knowledge.json")
_KNOWLEDGE_DIGEST: Final = hashlib.sha256(
    json.dumps(_KNOWLEDGE, sort_keys=True).encode()
).hexdigest()
CLASS_OF_TYPE: Final[dict[str, str]] = _KNOWLEDGE["class_of_type"]
NATIONAL_TYPES: Final = frozenset(_KNOWLEDGE["national_types"])
COUNTRY_TYPE: Final[str] = _KNOWLEDGE["country_type"]
_COUNTRY_PREFIX: Final = "country/"
_AREA_CODES: Final = frozenset(_KNOWLEDGE["code_systems"])
_INSIDE: Final = frozenset({"contained_in", "in_country", "subsidiary_of"})
_TOWN_TYPES: Final = frozenset(_KNOWLEDGE["town_types"])
_HOMES: Final[dict[str, str]] = _KNOWLEDGE["home_of_type"]
_NEAREST_REGION_KM: Final = 30
# Raise it when a key, an array or the words of a name are computed in another way.
FORMAT: Final = 5
_ALIGNED: Final = 8  # bytes
_LOW: Final = (1 << 32) - 1
OWN: Final = 8  # added to the kind of a name that the caller gave
MAIN: Final = 16  # added to the kind of the canonical name


class NameKind(IntEnum):
    """What a stored name can match."""

    NAME = 0
    WHOLE = 1  # only as a whole
    CODE = 2  # only as an area, since the code sources find the record itself
    AREA = 3  # the part of a subdivision code after the country
    WITHOUT_COUNTRY = 4  # a name of a national body, less its leading country


class _Draft(NamedTuple):
    """What the index needs to know about a record."""

    type: str
    parents: list[str]
    home: str
    prominence: float
    lat: float
    lon: float


def spellings(value: str) -> Iterator[str]:
    """Yield *value*, and its parts if it ends with its own initials in brackets."""
    yield value
    bracket = BRACKET.search(value)
    if bracket is None or not (bracket[1].isupper() and bracket[1].isalpha()):
        return
    rest = f"{value[: bracket.start()]} {value[bracket.end() :]}"
    if is_initials_of(bracket[1].lower(), split_words(rest)):
        yield rest
        if not value[bracket.end() :].strip():
            yield bracket[1]


def _number(value: object) -> float:
    return (
        float(value)
        if isinstance(value, int | float | str) and value != ""
        else math.nan
    )


def _home_of_id(entity_id: str) -> str:
    """Return the ISO code in the ID of a country or of an agency, or an empty text."""
    if entity_id.startswith(_COUNTRY_PREFIX):
        return entity_id.removeprefix(_COUNTRY_PREFIX)
    parts = entity_id.split(":")
    if parts[0] == "org/oecd" and len(parts) > 3 and len(parts[2]) == 3:
        return parts[2] if parts[2].isalpha() else ""
    return ""


@dataclass(frozen=True)
class Segment:
    """The index of one store, as arrays that can be read from a file in place."""

    # Each is an array.array, or a memoryview of the same type of number.
    arrays: Mapping[str, Any]
    types: list[str]

    def __len__(self) -> int:
        """Return the number of records."""
        return len(self.arrays["type"])

    def save(self, path: Path, *, source: str) -> None:
        """Write the index as one file: a header, and the arrays in the same order.

        Args:
            path: The file to write.
            source: A digest of what the index was built from.
        """
        header = {
            "format": FORMAT,
            "knowledge": _KNOWLEDGE_DIGEST,
            "source": source,
            "types": self.types,
            "checksum": self._checksum(),
            "arrays": [
                (name, values.typecode, len(values))
                for name, values in self.arrays.items()
                if isinstance(values, array)
            ],
        }
        start = json.dumps(header).encode()
        with path.open("wb") as file:
            file.write(len(start).to_bytes(_ALIGNED, "little"))
            file.write(start)
            for values in self.arrays.values():
                file.write(bytes(-file.tell() % _ALIGNED))
                file.write(memoryview(values))

    def _checksum(self) -> int:
        checksum = 0
        for values in self.arrays.values():
            checksum = zlib.crc32(memoryview(values).cast("B"), checksum)
        return checksum

    @classmethod
    def load(
        cls, file: Path | bytes, *, source: str, verify: bool = False
    ) -> Segment | None:
        """Map an index from a file, or read it from the content of one.

        Returns None if another version wrote it or it was built from other data than
        *source*.

        Args:
            file: The file, or its content.
            source: The digest that the index was saved with.
            verify: Whether to compare the arrays with their checksum, which reads the
                whole file. A file whose digest is known needs no such check.

        Raises:
            ValueError: The file is cut short, damaged or no index.
        """
        if isinstance(file, bytes):
            data = memoryview(file)
        else:
            with file.open("rb") as stream:
                data = memoryview(
                    mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
                )
        at = _ALIGNED + int.from_bytes(data[:_ALIGNED], "little")
        header = json.loads(bytes(data[_ALIGNED:at]))
        if not isinstance(header, dict):
            raise ValueError("The file is no index")
        if (
            header["format"] != FORMAT
            or header["knowledge"] != _KNOWLEDGE_DIGEST
            or header["source"] != source
            or sys.byteorder != "little"
        ):
            return None
        arrays = {}
        for name, typecode, count in header["arrays"]:
            at += -at % _ALIGNED
            end = at + count * array(typecode).itemsize
            if end > len(data):
                raise ValueError("The index is cut short")
            arrays[name] = data[at:end].cast(typecode)
            at = end
        segment = cls(arrays, header["types"])
        if verify and segment._checksum() != header["checksum"]:
            raise ValueError("The index is damaged")
        return segment

    def ids(self) -> set[str]:
        """Return the IDs of the records."""
        return {self.text("id", at) for at in range(len(self))}

    def records(self, key: int) -> list[int]:
        """Return the records whose ID has a key."""
        return _find(self.arrays["id_key"], self.arrays["id_key_to"], key)

    def find(self, key: int) -> list[int]:
        """Return the numbers filed under a key."""
        return _find(self.arrays["key"], self.arrays["key_to"], key)

    def near_words(self, keys: Iterable[int]) -> set[int]:
        """Return the words of the vocabulary with one of these shortened starts."""
        starts, to = self.arrays["start"], self.arrays["start_to"]
        return {hit for key in keys for hit in _find(starts, to, key)}

    def rows_with(self, word: str) -> Sequence[int]:
        """Return the names that have a word."""
        for at in self.find(key_of("word", word)):
            ends = self.arrays["with_word_at"]
            return self.arrays["with_word"][ends[at] : ends[at + 1]]
        return ()

    def text(self, table: str, at: int) -> str:
        ends = self.arrays[f"{table}_at"]
        return bytes(self.arrays[table][ends[at] : ends[at + 1]]).decode()


def _find(keys: Sequence[int], to: Sequence[int], key: int) -> list[int]:
    at, found = bisect_left(keys, key), []
    while at < len(keys) and keys[at] == key:
        found.append(to[at])
        at += 1
    return found


def _filed(key: int, to: int) -> int:
    """Return a key and the number under it as one number, which takes less memory."""
    return key << 32 | to


@dataclass
class _Builder:
    keys: list[int] = field(default_factory=list)
    rows: array[int] = field(default_factory=lambda: array("i"))
    kinds: array[int] = field(default_factory=lambda: array("B"))
    countries: array[int] = field(default_factory=lambda: array("i"))
    texts: list[str] = field(default_factory=list)
    words: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    follows: dict[str, set[int]] = field(default_factory=lambda: defaultdict(set))
    national: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))

    def add(self, at: int, draft: _Draft, value: str, kind: int, *, own: bool) -> None:
        words = split_words(value)
        if not words:
            return
        class_ = CLASS_OF_TYPE.get(draft.type, "other")
        row, body = len(self.rows), content(words, class_)
        self.rows.append(at)
        self.kinds.append(kind + OWN * own)
        if draft.type == COUNTRY_TYPE:
            self.countries.append(row)
        self.texts.append(value)
        if kind is NameKind.AREA:
            self.keys.append(_filed(key_of("area", *words), row))
            return
        filed = [("bag", *sorted(body)), ("run", run_together(words))]
        if kind % OWN in (NameKind.NAME, NameKind.WITHOUT_COUNTRY):
            begun = beginning(words, class_)
            filed += [("begins", *begun[:i]) for i in range(1, len(begun))]
        if len(body) > 2:
            filed += [
                ("hole", *sorted(body[:i] + body[i + 1 :])) for i in range(len(body))
            ]
        self.keys += [_filed(key_of(*parts), row) for parts in filed]
        if class_ == "company":
            for word in body[1:]:
                self.follows[word].add(at)
        for word in dict.fromkeys(words):
            self.words[word].append(row)
            if draft.type in NATIONAL_TYPES and draft.home:
                self.national[word].add(draft.home)

    def finish(self, ids: list[str], drafts: list[_Draft]) -> Segment:
        vocabulary = sorted(self.words)
        self.keys += [_filed(key_of("word", w), at) for at, w in enumerate(vocabulary)]
        id_keys = [_filed(key_of("id", eid), at) for at, eid in enumerate(ids)]
        starts = [
            _filed(key_of("del", start) >> 32, at)
            for at, word in enumerate(vocabulary)
            if len(word) > 2 and not word.isdigit()
            for start in shortened_starts(word)
        ]
        arrays: dict[str, Any] = {}
        for name, typecode, filed in (
            ("key", "Q", self.keys),
            ("id_key", "Q", id_keys),
            ("start", "I", starts),
        ):
            filed.sort()
            arrays[name] = array(typecode)
            arrays[f"{name}_to"] = array("i")
            last = -1
            for pair in filed:
                if pair != last:
                    arrays[name].append(pair >> 32)
                    arrays[f"{name}_to"].append(pair & _LOW)
                    last = pair
            filed.clear()
        for name, items in (("name", self.texts), ("word", vocabulary), ("id", ids)):
            blob = [item.encode() for item in items]
            arrays[name] = array("B", b"".join(blob))
            arrays[f"{name}_at"] = array("I", accumulate(map(len, blob), initial=0))
        for name, uses in (("follows", self.follows), ("national", self.national)):
            counts = [len(uses.get(word, ())) for word in vocabulary]
            arrays[f"word_{name}"] = array("H", counts)
        with_word = [self.words[word] for word in vocabulary]
        arrays["with_word"] = array("i", [row for rows in with_word for row in rows])
        arrays["with_word_at"] = array("I", accumulate(map(len, with_word), initial=0))
        types = sorted({draft.type for draft in drafts})
        number = {name: at for at, name in enumerate(types)}
        arrays["row"], arrays["kind"] = self.rows, self.kinds
        arrays["country"] = self.countries
        pairs = zip(self.rows, self.kinds, strict=True)
        arrays["own"] = array("i", sorted({at for at, kind in pairs if kind & OWN}))
        arrays["type"] = array("H", [number[draft.type] for draft in drafts])
        homes = [draft.home[:3].ljust(3) for draft in drafts]
        arrays["home"] = array("B", "".join(homes).encode("ascii"))
        for name in ("prominence", "lat", "lon"):
            arrays[name] = array("f", [getattr(draft, name) for draft in drafts])
        parents = [[key_of("id", p) for p in dict.fromkeys(d.parents)] for d in drafts]
        arrays["parent"] = array("Q", [key for keys in parents for key in keys])
        arrays["parent_at"] = array("I", accumulate(map(len, parents), initial=0))
        return Segment(arrays, types)


def build_segment(
    records: Mapping[str, EntityRecord],
    *,
    read: Callable[[list[str]], Mapping[str, EntityRecord]],
    country_names: Callable[[], Mapping[str, frozenset[str]]],
    names_of: Callable[[EntityRecord], Iterable[tuple[str, str]]] | None = None,
    own: Callable[[str, str], bool] = lambda entity_id, name: False,
) -> Segment:
    """Build the index of *records*.

    Args:
        records: The records, by ID.
        read: Reads the records that *records* only refer to, such as the region of a
            city that the caller added.
        country_names: Returns the ISO codes of the countries with each name, in words
            joined with spaces. Called only if a record is a national body.
        names_of: The values and kinds of the names to file for a record. By default
            all its names.
        own: Whether the caller gave a name to the record with an ID.
    """
    homes = _Homes(records, read)
    drafts = {eid: homes.draft(record) for eid, record in records.items()}
    _add_regions(drafts, homes)
    builder = _Builder()
    for at, (entity_id, draft) in enumerate(drafts.items()):
        record = records[entity_id]
        filed: set[str] = set()
        for value, kind in _names(record, draft, country_names, names_of):
            if _is_lower_code(value) and not own(entity_id, value):
                continue
            for spelling in spellings(value):
                written = spelling.casefold()
                if written not in filed:
                    filed.add(written)
                    builder.add(at, draft, spelling, kind, own=own(entity_id, value))
    return builder.finish(list(drafts), list(drafts.values()))


def _names(
    record: EntityRecord,
    draft: _Draft,
    country_names: Callable[[], Mapping[str, frozenset[str]]],
    names_of: Callable[[EntityRecord], Iterable[tuple[str, str]]] | None,
) -> Iterator[tuple[str, int]]:
    values = (
        [(name.value, name.kind) for name in record.names]
        if names_of is None
        else list(names_of(record))
    )
    if names_of is None and all(v != record.canonical_name for v, _ in values):
        values.insert(0, (record.canonical_name, "canonical"))
    # Of two rows with one name, the first one counts.
    values.sort(key=lambda pair: (pair[1] != "canonical", pair[1] != "whole"))
    for value, kind in values:
        main = MAIN * (kind == "canonical")
        yield value, main + (NameKind.WHOLE if kind == "whole" else NameKind.NAME)
    for code in record.codes:
        if code.system in _AREA_CODES:
            yield code.value, NameKind.CODE
            if "-" in code.value:
                yield code.value.split("-", 1)[1], NameKind.AREA
    if draft.type not in NATIONAL_TYPES or not draft.home:
        return
    countries = country_names()
    for value, _ in values:
        for spelling in spellings(value):
            parts = spelling.split()
            for i in range(1, min(4, len(parts) - 1)):
                named = " ".join(split_words(" ".join(parts[:i])))
                if draft.home in countries.get(named, ()):
                    yield " ".join(parts[i:]), NameKind.WITHOUT_COUNTRY


def _is_lower_code(name: str) -> bool:
    """Whether a name repeats a code of two or three letters in lower case."""
    return len(name) < 4 and name.isascii() and name.isalpha() and name.islower()


class _Homes:
    """Finds the country of each record."""

    def __init__(
        self,
        records: Mapping[str, EntityRecord],
        read: Callable[[list[str]], Mapping[str, EntityRecord]],
    ) -> None:
        self._records = records
        self._read = read
        self._others: dict[str, list[str] | None] = {}

    def exists(self, entity_id: str) -> bool:
        """Whether there is a record with an ID, here or among the others."""
        return self._parents(entity_id) is not None

    def _parents(self, entity_id: str) -> list[str] | None:
        record = self._records.get(entity_id)
        if record is not None:
            return _parent_ids(record)
        if entity_id not in self._others:
            found = self._read([entity_id]).get(entity_id)
            self._others[entity_id] = None if found is None else _parent_ids(found)
        return self._others[entity_id]

    def draft(self, record: EntityRecord) -> _Draft:
        parents = _parent_ids(record)
        attributes = record.attributes
        return _Draft(
            type=record.entity_type,
            parents=parents,
            home=self._home(record, parents),
            prominence=record.prominence or 0.0,
            lat=_number(attributes.get("centroid_lat")),
            lon=_number(attributes.get("centroid_lon")),
        )

    def _home(self, record: EntityRecord, parents: list[str]) -> str:
        if home := _home_of_id(record.entity_id):
            return home
        seen, todo = {record.entity_id}, list(parents)
        while todo:
            parent = todo.pop(0)
            if parent.startswith(_COUNTRY_PREFIX):
                return parent.removeprefix(_COUNTRY_PREFIX)
            if parent not in seen and not parent.startswith("undata"):
                seen.add(parent)
                todo += self._parents(parent) or ()
        return _HOMES.get(record.entity_type, "")


def _parent_ids(record: EntityRecord) -> list[str]:
    parents = [r.target_id for r in record.relations if r.relation_type in _INSIDE]
    if record.country_code and not record.entity_id.startswith(_COUNTRY_PREFIX):
        iso3 = iso2_to_iso3(record.country_code.split("-")[0].upper())
        if iso3:
            parents.append(f"{_COUNTRY_PREFIX}{iso3}")
    return parents


def _add_regions(drafts: dict[str, _Draft], homes: _Homes) -> None:
    """Give a town that has only a country the region of the nearest one near it."""
    grid: dict[tuple[int, int], list[tuple[float, float, str]]] = defaultdict(list)
    lone: list[str] = []
    for entity_id, draft in drafts.items():
        if math.isnan(draft.lat) or draft.type not in _TOWN_TYPES:
            continue
        if any(
            not p.startswith(_COUNTRY_PREFIX) and homes.exists(p) for p in draft.parents
        ):
            cell = int(draft.lat * 2), int(draft.lon * 2)
            grid[cell].append((draft.lat, draft.lon, entity_id))
        else:
            lone.append(entity_id)
    for entity_id in lone:
        draft = drafts[entity_id]
        row, column = int(draft.lat * 2), int(draft.lon * 2)
        near = [
            (kilometres(draft.lat, draft.lon, lat, lon), other)
            for i in (-1, 0, 1)
            for j in (-1, 0, 1)
            for lat, lon, other in grid.get((row + i, column + j), ())
            if drafts[other].home == draft.home
        ]
        if near and min(near)[0] < _NEAREST_REGION_KM:
            draft.parents.extend(
                parent
                for parent in drafts[min(near)[1]].parents
                if not parent.startswith(_COUNTRY_PREFIX)
            )


def country_names(records: Iterable[EntityRecord]) -> dict[str, frozenset[str]]:
    """Return the ISO codes of the countries with each name, in words."""
    found: dict[str, set[str]] = defaultdict(set)
    for record in records:
        if record.entity_type == COUNTRY_TYPE and (
            home := _home_of_id(record.entity_id)
        ):
            for value in (
                *(n.value for n in record.names),
                *(c.value for c in record.codes if c.system in _AREA_CODES),
            ):
                found[" ".join(split_words(value))].add(home)
    return {name: frozenset(homes) for name, homes in found.items()}
