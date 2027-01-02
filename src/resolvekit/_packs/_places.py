"""Place types that the parse policy of every pack reads.

A user can load records of any type into any domain, so each pack can hold places.
"""

from __future__ import annotations

from functools import partial

from resolvekit._shared.parse_scope import index_scope

# Entity-type prefixes that belong to the SMALL index group (countries, admin1,
# regions, continents, continental unions). Used to gate the LARGE index.
_SMALL_ENTITY_TYPE_PREFIXES: frozenset[str] = frozenset(
    {
        "geo.country",
        "geo.admin1",
        "geo.region",
        "geo.subregion",
        "geo.continent",
        "geo.continental_union",
        "geo.organization",
    }
)

# The types of places smaller than a country.
SMALL_PLACES: frozenset[str] = frozenset(
    {"geo.city", *(f"geo.admin{level}" for level in range(1, 6))}
)

small_place_scope = partial(index_scope, _SMALL_ENTITY_TYPE_PREFIXES)

# Bodies with member countries. They are organizations too.
BODY_TYPES: frozenset[str] = frozenset({"geo.organization", "geo.continental_union"})

# "South America" in a text rarely means the continent as a mention.
UNREPORTED_PLACES: frozenset[str] = frozenset({"geo.continent"})
