"""The links above the places of a pack, when the areas in between are in other packs."""

from collections.abc import Collection, Iterable, Mapping


def areas_above(
    places: Iterable[str], *, parents: Mapping[str, Collection[str]]
) -> set[str]:
    """Return every area above *places* that is not one of them.

    A pack that also holds the links of these areas has every path from its places to
    their countries, so "Cambridge" is inside Ontario without the district in between.

    Args:
        places: IDs of cities and administrative areas.
        parents: The ``contained_in`` links of cities and administrative areas in all
            packs. An ID without links there, such as a country, is not in the result.
    """
    held = set(places)
    above: set[str] = set()
    level = held
    while level:
        level = {
            parent
            for place in level
            for parent in parents.get(place, ())
            if parent in parents
        } - above
        above |= level
    return above - held
