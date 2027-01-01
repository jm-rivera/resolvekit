"""Decide which record of a catalogue a text names."""

from resolvekit._core.matching.catalogue import Catalogue
from resolvekit._core.matching.index import Segment, build_segment, country_names
from resolvekit._core.matching.matcher import (
    CodeHit,
    Decision,
    Match,
    NameMatcher,
    Refusal,
    Scope,
)

__all__ = [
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
]
