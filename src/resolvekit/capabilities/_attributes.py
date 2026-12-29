"""Compare the words of a text with the attributes of its candidates."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, override

from resolvekit.capabilities._declarations import Capability, Entries

if TYPE_CHECKING:
    from resolvekit.core.model import EntityRecord

type _Words = tuple[str, ...]

# "FoodStampRecipients" is three words, and "GDP" is one.
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[^\W\d_A-Z]+|\d+")


@dataclass(frozen=True, slots=True)
class _Vocabulary:
    """The attribute values that each phrase names, and the longest phrase."""

    values: Mapping[_Words, frozenset[tuple[str, str]]]
    longest: int


@dataclass(frozen=True, slots=True)
class MatchAttributes(Capability):
    """Check the values that a text names against the attributes of a candidate.

    A text names a value when it contains all its words in order, so "female
    population" names ``sex="Female"``. A candidate with that value agrees. One with
    another value of the same attribute is contradicted, and one without the
    attribute is not judged. Only text values are read.

    Attributes:
        attributes: The attributes to compare, such as ``("sex", "age")``.
    """

    attributes: tuple[str, ...]

    def __post_init__(self) -> None:
        if isinstance(self.attributes, str) or not self.attributes:
            raise ValueError("MatchAttributes requires a sequence of attribute names")
        object.__setattr__(self, "attributes", tuple(self.attributes))

    @override
    def build(self, entries: Entries) -> _Vocabulary:
        values: defaultdict[_Words, set[tuple[str, str]]] = defaultdict(set)
        seen: set[tuple[str, str]] = set()
        for _, attributes in entries.attributes():
            for name in self.attributes:
                value = attributes.get(name)
                if isinstance(value, str) and (name, value) not in seen:
                    seen.add((name, value))
                    if words := _words(value):
                        values[words].add((name, value))
        return _Vocabulary(
            {words: frozenset(named) for words, named in values.items()},
            max(map(len, values), default=0),
        )

    @override
    def compare(
        self, text: str, entities: Sequence[EntityRecord], index: _Vocabulary
    ) -> list[int]:
        named = _named(_words(text), index)
        if not named:
            return [0] * len(entities)
        return [_support(entity.attributes, named) for entity in entities]


def _words(text: str) -> _Words:
    return tuple(word.casefold() for word in _WORD.findall(text))


def _named(words: _Words, index: _Vocabulary) -> dict[str, set[str]]:
    """Return the values that the text names, by attribute. A longer phrase wins."""
    named: defaultdict[str, set[str]] = defaultdict(set)
    start = 0
    while start < len(words):
        for length in range(min(index.longest, len(words) - start), 0, -1):
            if found := index.values.get(words[start : start + length]):
                for name, value in found:
                    named[name].add(value)
                start += length
                break
        else:
            start += 1
    return named


def _support(attributes: Mapping[str, object], named: Mapping[str, set[str]]) -> int:
    agreed = 0
    for name, values in named.items():
        value = attributes.get(name)
        if value is None:
            continue
        if value not in values:
            return -1
        agreed += 1
    return agreed
