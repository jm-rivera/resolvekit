"""Which mentions in a text are ordinary words, and not the place with that name.

"House", "Tower" and "Junior" are small towns. In a text, such a word is the place
only if the text says where it is: "House, New Mexico".
"""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files
from typing import TYPE_CHECKING, Final, NamedTuple

from resolvekit._packs._places import SMALL_PLACES

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from resolvekit._core.model import EntityRecord

# The prominence from which a place is meant by a word with a capital. "Nice" and "Split"
# have that of the first line, and "Goma" and "Salta" that of the second.
_WELL_KNOWN: Final = 0.2
_KNOWN: Final = 0.13  # for words that are not common


class _Words(NamedTuple):
    common: frozenset[str]
    ordinary: frozenset[str]
    also_capital: frozenset[str]


@cache
def _words() -> _Words:
    lists = json.loads(
        files("resolvekit._packs.geo").joinpath("ordinary_words.json").read_bytes()
    )
    return _Words(*(frozenset(lists[kind]) for kind in _Words._fields))


def is_ordinary_word(text: str, owners: Callable[[], Iterable[EntityRecord]]) -> bool:
    """Whether *text* is sooner a word or a number than the name of its *owners*.

    Args:
        text: The mention, as the text has it.
        owners: Reads the places that it can name.
    """
    words, word = _words(), text.casefold()
    is_number = not any(map(str.isalpha, text))
    is_common = text.islower() and word in words.common
    is_rare = word in words.common or word in words.ordinary
    if text.islower():
        is_rare = is_rare or word in words.also_capital
    if not (is_number or is_common or is_rare):
        return False
    places = [*owners()]
    enough = _WELL_KNOWN if word in words.common else _KNOWN
    return all(place.entity_type in SMALL_PLACES for place in places) and (
        is_number
        or is_common
        or all((place.prominence or 0) < enough for place in places)
    )
