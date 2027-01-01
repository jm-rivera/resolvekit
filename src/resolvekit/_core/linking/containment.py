"""The rule for which ``contained_in`` links place an entity in a container.

A link between two countries is political. It ties a territory to its sovereign,
so it counts only within a country. Guam is within the United States, but not
within Northern America. ``Resolver.within`` walks down from a container and
``parent_ids`` walks up from a candidate, and both apply this rule to each link.
"""

from weakref import WeakKeyDictionary

from resolvekit._core.store import EntityStore
from resolvekit._core.util.iso_codes import iso_code_of

COUNTRY_TYPE = "geo.country"
# Links a place to its country in the data packs that must be downloaded. The areas in
# between are in several packs, and some may not be loaded. A walk without a limit on
# its depth follows these links besides ``contained_in``.
COUNTRY_RELATION = "in_country"
# No record of these types stands for a country group. A group can define such a
# region, which stays a place.
PLACE_TYPES = frozenset(
    {
        "geo.continent",
        "geo.subregion",
        COUNTRY_TYPE,
        "geo.admin1",
        "geo.admin2",
        "geo.admin3",
        "geo.admin4",
        "geo.admin5",
        "geo.city",
    }
)
# The nodes of the geographic hierarchy, which come before other records with their name.
# ``geo.subregion`` covers the UN M.49 sub-regions.
HIERARCHY_TYPES = frozenset({"geo.continent", "geo.subregion"})
# ``geo.region`` covers statistical aggregates.
REGION_TYPES = HIERARCHY_TYPES | {"geo.region"}

_COUNTRIES: WeakKeyDictionary[EntityStore, dict[str, list[str]]] = WeakKeyDictionary()


def countries_with_code(code: str, store: EntityStore) -> list[str]:
    """Return the entities with the country code *code*, usually one or none.

    The code is an ISO alpha-2 or alpha-3 code, told apart by its length. A
    country without an ISO code goes by the code in its ID, such as ``"ATB"`` for
    ``country/ATB``. A code that nothing has is read as :func:`iso_code_of` does, so
    "UK" is the United Kingdom unless a record of the user has that code.
    """
    for one in dict.fromkeys((code.upper(), iso_code_of(code))):
        system = "iso3" if len(one) == 3 else "iso2"
        if owners := store.lookup_code(system, one.lower()):
            return owners
        if owners := _countries_by_id(store).get(one):
            return owners
    return []


def has_countries(store: EntityStore) -> bool:
    """Whether *store* holds a country."""
    return bool(_countries_by_id(store))


def _countries_by_id(store: EntityStore) -> dict[str, list[str]]:
    """Return the countries by the part of their ID after the namespace, in capitals.

    The names are read once for each store, because every record has to be looked at.
    """
    found = _COUNTRIES.get(store)
    if found is None:
        names = store.iter_names(entity_type_prefixes=frozenset({COUNTRY_TYPE}))
        found = {}
        for entity_id in dict.fromkeys(row[1] for row in names):
            code = entity_id.split("/", 1)[-1].upper()
            found.setdefault(code, []).append(entity_id)
        _COUNTRIES[store] = found
    return found


def counts_country_links(container_type: str | None) -> bool:
    """Whether links between two countries count within a container of this type."""
    return container_type == COUNTRY_TYPE


def is_country_link(child_type: str | None, parent_type: str | None) -> bool:
    """Whether a link joins a country to a country."""
    return child_type == COUNTRY_TYPE and parent_type == COUNTRY_TYPE
