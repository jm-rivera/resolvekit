"""Links from places to their countries, which leave out the areas in between."""

from collections.abc import Collection, Iterable, Iterator, Mapping, Set


def country_links(
    places: Iterable[str],
    *,
    parents: Mapping[str, Collection[str]],
    countries: Set[str],
) -> Iterator[tuple[str, str]]:
    """Yield each place with its country, if only other areas link the two.

    Args:
        places: IDs of cities and administrative areas.
        parents: The ``contained_in`` links of places in all packs.
        countries: IDs of countries. The search goes no further up than these, so a
            place in a territory gets the territory.
    """
    for place in places:
        direct = set(parents.get(place, ()))
        seen = {place}
        areas = [*direct - countries]
        found: set[str] = set()
        while areas:
            area = areas.pop()
            if area in seen:
                continue
            seen.add(area)
            above = set(parents.get(area, ()))
            found |= above & countries
            areas.extend(above - countries)
        for country in sorted(found - direct):
            yield place, country
