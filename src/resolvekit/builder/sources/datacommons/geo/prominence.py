"""Prominence helpers.

Population comes from Data Commons and is fetched here. Sitelink counts come from
:mod:`resolvekit.builder.sources.wikidata.sitelinks`.
"""

from __future__ import annotations

import math

from resolvekit.builder.sources.datacommons.client import DataCommons

# Region types that get prominence from the countries they contain.
REGION_TIER_TYPES: frozenset[str] = frozenset(
    {"geo.subregion", "geo.continental_union", "geo.region"}
)


def fetch_population(
    *,
    dc: DataCommons,
    entity_ids: list[str],
) -> dict[str, float]:
    """Return {entity_id: population} for entities with a Count_Person obs."""
    return dc.fetch_observations(entity_ids, variable_dcid="Count_Person")


def compute_prominence(
    *,
    sitelinks: dict[str, int],
    populations: dict[str, float],
) -> dict[str, float]:
    """Normalize raw signals to [0, 1] per pack and merge.

    Sitelink counts and log10(population + 1) are normalized to [0, 1] in separate
    buckets. A sitelink value wins over a population value. A bucket with one
    entity gives it 0.5, the neutral point.
    """
    if not sitelinks and not populations:
        return {}

    out: dict[str, float] = {}
    _apply_bucket(out, {str(eid): float(v) for eid, v in sitelinks.items()})

    pop_bucket = {
        str(eid): math.log10(pv + 1)
        for eid, pv in populations.items()
        if str(eid) not in out
    }
    _apply_bucket(out, pop_bucket)

    return out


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
