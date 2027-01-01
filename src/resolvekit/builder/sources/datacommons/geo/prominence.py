"""Prominence helpers.

Population comes from Data Commons and is fetched here. Sitelink counts come from
:mod:`resolvekit.builder.sources.wikidata.sitelinks`.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Iterable

from resolvekit.builder.sources.datacommons.client import DataCommons

# Region types that get prominence from the countries they contain.
REGION_TIER_TYPES: frozenset[str] = frozenset(
    {"geo.subregion", "geo.continental_union", "geo.region"}
)

# Sitelinks of the country that has the most, Türkiye. ``compute_prominence``
# gives it 1.0, so places on this scale compare with countries.
_MOST_SITELINKS = 434

# The median number of sitelinks of cities by their population, from 60,515 cities with
# both.
_SITELINKS_BY_POPULATION = (
    (0, 0),
    (100, 10),
    (1_000, 16),
    (10_000, 27),
    (100_000, 44),
    (1_000_000, 94),
    (10_000_000, 223),
)


def fetch_population(
    *,
    dc: DataCommons,
    entity_ids: list[str],
) -> dict[str, float]:
    """Return {entity_id: population} for entities with a Count_Person obs."""
    return dc.fetch_observations(entity_ids, variable_dcid="Count_Person")


def compute_prominence(*, sitelinks: dict[str, int]) -> dict[str, float]:
    """Normalize the sitelink counts of one entity type to [0, 1].

    A type with one counted entity gives it 0.5, the neutral point.
    """
    out: dict[str, float] = {}
    _apply_bucket(out, {eid: float(count) for eid, count in sitelinks.items()})
    return out


def compute_place_prominence(
    places: Iterable[str],
    *,
    sitelinks: dict[str, int],
    populations: dict[str, float],
) -> dict[str, float]:
    """Rank cities and administrative areas by their sitelinks, from 0 to 1.

    A place without a sitelink count gets the usual count of cities with its
    population, and a place with neither gets 0.0. Without a value it would rank at
    0.5, above nearly every town. All types share the scale of countries, because a
    city, the province around it and a country can have one name.
    """
    counts: dict[str, float] = dict.fromkeys(places, 0)
    counts |= {eid: _usual_sitelinks(people) for eid, people in populations.items()}
    counts |= sitelinks
    return {eid: min(1.0, count / _MOST_SITELINKS) for eid, count in counts.items()}


def _usual_sitelinks(population: float) -> float:
    """Return the sitelinks of a usual city with this population."""
    points = _SITELINKS_BY_POPULATION
    place = min(
        bisect.bisect_right(points, population, key=lambda point: point[0]),
        len(points) - 1,
    )
    (small, few), (large, many) = points[place - 1], points[place]
    share = math.log((population + 1) / (small + 1), (large + 1) / (small + 1))
    return few + min(1.0, share) * (many - few)


def _apply_bucket(out: dict[str, float], bucket: dict[str, float]) -> None:
    """Min-max normalize ``bucket`` into [0, 1] and write into ``out``.

    A single-entity bucket gets 0.5, the neutral point.
    """
    if not bucket:
        return
    if len(bucket) <= 1:
        for entity_id in bucket:
            out[entity_id] = 0.5
        return
    lo = min(bucket.values())
    denom = max(max(bucket.values()) - lo, 1e-9)
    for entity_id, value in bucket.items():
        out[entity_id] = max(0.0, min(1.0, (value - lo) / denom))


def compute_containment_prominence(
    *,
    region_members: dict[str, list[str]],
    country_prominence: dict[str, float],
    region_types: dict[str, str],
) -> dict[str, float]:
    """Compute prominence for region-tier entities from their member countries.

    A region's raw score is the sum of its member countries' prominence, so both
    size and weight of membership count. Scores are normalized per entity type,
    because continents, subregions, geo.regions and unions differ in scale. A
    region with no scored member gets a raw score of 0.0 and stays in its bucket.

    Args:
        region_members: Region id to all member ids, direct and transitive. The
            caller resolves transitive membership. Ids without country prominence
            are ignored.
        country_prominence: Country id to prominence in [0, 1].
        region_types: Region id to entity type. Regions absent here are skipped.

    Returns:
        ``{region_id: prominence}`` in [0, 1] for every region in both
        ``region_members`` and ``region_types``.
    """
    if not region_members:
        return {}

    raw: dict[str, float] = {}
    for region_id, members in region_members.items():
        if region_id not in region_types:
            continue
        raw[region_id] = sum(
            country_prominence[mid] for mid in members if mid in country_prominence
        )

    if not raw:
        return {}

    buckets: dict[str, dict[str, float]] = {}
    for region_id, score in raw.items():
        entity_type = region_types[region_id]
        buckets.setdefault(entity_type, {})[region_id] = score

    out: dict[str, float] = {}
    for bucket in buckets.values():
        _apply_bucket(out, bucket)

    return out
