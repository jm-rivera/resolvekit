"""The rule for which ``contained_in`` links place an entity in a container.

A link between two countries is political. It ties a territory to its sovereign,
so it counts only within a country. Guam is within the United States, but not
within Northern America. ``Resolver.within`` walks down from a container and
``parent_ids`` walks up from a candidate, and both apply this rule to each link.
"""

COUNTRY_TYPE = "geo.country"


def counts_country_links(container_type: str | None) -> bool:
    """Whether links between two countries count within a container of this type."""
    return container_type == COUNTRY_TYPE


def is_country_link(child_type: str | None, parent_type: str | None) -> bool:
    """Whether a link joins a country to a country."""
    return child_type == COUNTRY_TYPE and parent_type == COUNTRY_TYPE
