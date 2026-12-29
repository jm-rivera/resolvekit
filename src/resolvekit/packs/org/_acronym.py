"""``is_acronym_like`` for the org pack.

Routing, the acronym source, the feature extractor and the decision policy share
it.
"""

from __future__ import annotations

ACRONYM_MIN_LENGTH = 2
ACRONYM_MAX_LENGTH = 10
ACRONYM_UPPERCASE_RATIO = 0.5
ACRONYM_VOWEL_RATIO = 0.5
ACRONYM_SHORT_LENGTH = 5  # treat as acronym if <= this length regardless of vowels

_VOWELS = "aeiou"


def is_acronym_like(text: str) -> bool:
    """Whether *text* is short, mostly uppercase and has few vowels ("IMF", "NATO").

    At least half the characters must be uppercase, so "imf" is not one. The first
    character has no rule of its own.
    """
    length = len(text)
    if not ACRONYM_MIN_LENGTH <= length <= ACRONYM_MAX_LENGTH:
        return False

    upper_ratio = sum(c.isupper() for c in text) / length
    if upper_ratio < ACRONYM_UPPERCASE_RATIO:
        return False

    vowel_count = sum(c in _VOWELS for c in text.lower())
    return vowel_count / length < ACRONYM_VOWEL_RATIO or length <= ACRONYM_SHORT_LENGTH
