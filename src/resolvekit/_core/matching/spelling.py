"""How likely a typed word is to be a slip, and how likely to be a name of its own."""

from __future__ import annotations

import itertools
import math
import sys
from array import array
from bisect import bisect_left
from collections import Counter
from functools import cache
from importlib.resources import files
from typing import Final

from resolvekit._core.matching.words import key_of, load_data

_UNSEEN_LETTER: Final = 1 / 60


def shortened_starts(word: str) -> set[str]:
    """Return the start of *word* with up to two letters left out, one if it is short.

    Two words that share one can be two slips apart.
    """
    start = word[:7]
    one = {start[:i] + start[i + 1 :] for i in range(len(start))}
    if len(start) <= 5:
        return one | {start}
    return one | {start} | {x[:i] + x[i + 1 :] for x in one for i in range(len(x))}


def letter_runs(word: str) -> list[list[str]]:
    """Return each letter of *word* with up to three letters before it."""
    padded = f"^^^{word}$"
    return [[padded[i - n : i + 1] for n in range(4)] for i in range(3, len(padded))]


@cache
def _run_counts() -> tuple[dict[str, int], Counter[str], Counter[str]]:
    runs: dict[str, int] = load_data("letters.json")
    before: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    for run, count in runs.items():
        before[run[:-1]] += count
        kinds[run[:-1]] += 1
    return runs, before, kinds


@cache
def _listed_words(name: str) -> array[int]:
    path = files("resolvekit._core.matching").joinpath("data", name)
    words = array("I", path.read_bytes())
    if sys.byteorder != "little":
        words.byteswap()
    return words


def _is_listed(word: str, name: str) -> bool:
    words, key = _listed_words(name), key_of("word", word) >> 32
    at = bisect_left(words, key)
    return at < len(words) and words[at] == key


def is_town_word(word: str) -> bool:
    """Whether the name of some town has the word, in any pack of resolvekit."""
    return _is_listed(word, "town_words.bin")


def is_known_name(word: str) -> bool:
    """Whether the word is a surname or a company that the packs need not have."""
    return _is_listed(word, "known_names.bin")


def bits_as_a_name(word: str) -> float:
    """Return the bits that spell *word* in the way the words of the catalogue are."""
    runs, before, kinds = _run_counts()
    total = 0.0
    for letter in letter_runs(word):
        chance = _UNSEEN_LETTER
        for run in letter:
            if seen := before.get(run[:-1]):
                weight = kinds[run[:-1]]
                chance = (runs.get(run, 0) + weight * chance) / (seen + weight)
        total -= math.log2(chance)
    return total


def _undoubled(word: str) -> str:
    return "".join(letter for letter, _ in itertools.groupby(word))


def bits_as_a_slip(
    typed: str, meant: str, distance: int, prices: dict[str, float]
) -> float:
    """Return the bits that say where the slips from *meant* to *typed* are."""
    place = math.log2(len(meant) + 1)
    # A letter that is doubled, or no longer so, says nothing of which letter it is.
    doubled = _undoubled(typed) == _undoubled(meant)
    if distance > 1:
        kind = place + prices["slip"] + prices["second_slip"]
        kind += 2 if doubled or len(typed) < len(meant) else 7
    elif doubled or len(typed) < len(meant) or sorted(typed) == sorted(meant):
        kind = 1.0
    else:
        kind = 4.7
    first = prices["first_letter"] if typed[0] != meant[0] else 0
    return prices["slip"] + place + kind + first
