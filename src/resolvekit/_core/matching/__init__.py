"""Decide which record of a catalogue a text names."""

from resolvekit._core.matching.catalogue import Catalogue
from resolvekit._core.matching.index import (
    COUNTRY_TYPE,
    NATIONAL_TYPES,
    Segment,
    build_segment,
    country_names,
)
from resolvekit._core.matching.matcher import (
    CodeHit,
    Decision,
    Match,
    NameMatcher,
    Refusal,
    Scope,
)
from resolvekit._core.matching.spelling import is_town_word

__all__ = [
    "COUNTRY_TYPE",
    "NATIONAL_TYPES",
    "Catalogue",
    "CodeHit",
    "Decision",
    "Match",
    "NameMatcher",
    "Refusal",
    "Scope",
    "Segment",
    "build_segment",
    "country_names",
    "is_town_word",
]
