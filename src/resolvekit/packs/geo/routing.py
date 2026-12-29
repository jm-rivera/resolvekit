"""Geo routing heuristics.

``GeoPack`` declares ``geo_scoring_fn`` as its ``RoutingHints.scoring_fn``, and
``AutoRouter`` calls it, so the engine has no geo-specific branch.
"""

from __future__ import annotations

import re
from typing import Final

from resolvekit.packs.geo.sources.query_shapes import SUBDIVISION_PATTERN, has_rep_word

# ISO code patterns (2-letter and 3-letter country codes)
_ISO2_PATTERN: Final = re.compile(r"^[A-Za-z]{2}$")
_ISO3_PATTERN: Final = re.compile(r"^[A-Za-z]{3}$")

# 4-10 character mostly-uppercase alphabetic tokens (DPRK, NATO, ASEAN, LDCs).
# Many geo group entities (continental unions, world regions, country alliances)
# use acronyms of this shape.  A moderate boost ensures these route to geo so
# the geo pack can compete against org, which already boosts acronyms heavily.
_GEO_ACRONYM_PATTERN: Final = re.compile(r"^[A-Za-z]{4,10}$")

# Geo snapshot group alias pattern: 1-5 uppercase letters followed by 1-2 digits
# (EU28, EU27, EU25, EU15, EU12, G7, G8, G20, G77).  These entities live in
# the geo pack but contain digits that exclude them from _GEO_ACRONYM_PATTERN.
_GEO_SNAPSHOT_ALIAS_PATTERN: Final = re.compile(r"^[A-Z]{1,5}[0-9]{1,2}$")

# Period-delimited letter initialism (U.S.A., U.K., D.C.).  These alias real
# geo entities but contain only single letters and periods, so they miss every
# alphabetic-token pattern above.  Matched case-insensitively.
_DOTTED_INITIALISM_PATTERN: Final = re.compile(r"^(?:[A-Za-z]\.){1,5}[A-Za-z]?$")

# Uppercase ratio from which a token reads as an acronym. It matches the org
# pack's ``ACRONYM_UPPERCASE_RATIO``, so that geo stays in multi-pack routing
# whenever org boosts a token ("fRaNcE", "CHIna").
_ACRONYM_UPPERCASE_RATIO: Final = 0.5

# Geographic name suffixes (e.g., Finland, Pakistan, California)
_GEO_SUFFIXES: Final = frozenset(
    {"land", "stan", "ia", "ica", "nia", "ria", "ey", "ay"}
)


def geo_scoring_fn(text: str, text_lower: str) -> float:
    """Score likelihood of geo domain.

    Boosts score for ISO codes, geographic suffixes, multi-word names,
    snapshot group aliases (EU28, G7, G8), and uppercase acronyms that
    could be geo group entities (NATO, ASEAN, DPRK).

    Args:
        text: Original query text.
        text_lower: Lowercased query text.

    Returns:
        Heuristic score in [0, 1].
    """
    score = 0.5  # Base score

    if _ISO2_PATTERN.match(text) or SUBDIVISION_PATTERN.match(text):
        score += 0.3
    elif _ISO3_PATTERN.match(text):
        score += 0.2
    elif _GEO_SNAPSHOT_ALIAS_PATTERN.match(text):
        # Group aliases such as EU28 and G7 are geo entities. This is enough to route to
        # geo alongside org.
        score += 0.15
    elif _DOTTED_INITIALISM_PATTERN.match(text):
        # Initialisms such as U.S.A. alias geo entities, and the org pack reads them as
        # acronyms.
        score += 0.15
    elif _GEO_ACRONYM_PATTERN.match(text) and (
        sum(c.isupper() for c in text) / len(text) >= _ACRONYM_UPPERCASE_RATIO
    ):
        # Many geo groups (DPRK, NATO, BRICS, LDCs) have this shape, as do mixed-case
        # country names ("fRaNcE").
        score += 0.15

    elif has_rep_word(text) and text.isupper():
        # "MALI REP" reads as an acronym to the org pack, like the short tokens
        # above. Give it the same boost so the country pack is searched too.
        score += 0.15

    if any(text_lower.endswith(suffix) for suffix in _GEO_SUFFIXES):
        score += 0.25

    # Multi-word names that aren't all caps (e.g., "United States" vs "USA")
    if " " in text and not text.isupper():
        score += 0.1

    return min(score, 1.0)
