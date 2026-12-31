"""The rule for which ``contained_in`` links place an entity in a container.

A link between two countries is political. It ties a territory to its sovereign,
so it counts only within a country. Guam is within the United States, but not
within Northern America. ``Resolver.within`` walks down from a container and
``parent_ids`` walks up from a candidate, and both apply this rule to each link.
"""

from resolvekit._core.store import EntityStore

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


def countries_with_code(code: str, store: EntityStore) -> list[str]:
    """Return the countries that a context country code stands for.

    The code is an ISO alpha-2 or alpha-3 code, told apart by its length. A
    country without an ISO code goes by the code in its ID, such as ``"ATB"`` for
    ``country/ATB``.
    """
    system = "iso3" if len(code) == 3 else "iso2"
    if owners := store.lookup_code(system, code.lower()):
        return owners
    entity_id = f"country/{code.upper()}"
    return [entity_id] if store.get_entity(entity_id) is not None else []


def counts_country_links(container_type: str | None) -> bool:
    """Whether links between two countries count within a container of this type."""
    return container_type == COUNTRY_TYPE


def is_country_link(child_type: str | None, parent_type: str | None) -> bool:
    """Whether a link joins a country to a country."""
    return child_type == COUNTRY_TYPE and parent_type == COUNTRY_TYPE
