"""Admin-hierarchy traversal: dispatcher, two algorithm variants, seed-frontier prepass."""

from __future__ import annotations

from collections.abc import Callable

from resolvekit.builder.sources.datacommons.geo._streaming import (
    StreamProgressContext,
    stream_parent_children,
)
from resolvekit.builder.sources.datacommons.geo.dc_api import GeoDcApi
from resolvekit.builder.sources.datacommons.geo.mappings import (
    DISCOVERY_PARENT_BATCH_SIZE,
    PLACE_TYPE_ADMINISTRATIVE_AREA,
    PLACE_TYPE_CITY,
)
from resolvekit.builder.sources.discovery_events import (
    UnitBatch,
    UnitComplete,
    UnitStart,
)
from resolvekit.builder.sources.protocol import (
    DiscoveryBatchFn,
    DiscoveryProgressFn,
    RetryFn,
)
from resolvekit.builder.utils import chunk_list


def discover_requested_admin_entities_incremental(
    *,
    dc_api: GeoDcApi,
    with_retries: RetryFn,
    requested_raw_types: set[str],
    requested_admin_levels: set[int],
    admin_place_types: list[tuple[int, str]],
    countries: Callable[[], list[str]],
    emit_entities: DiscoveryBatchFn,
    emit_progress: DiscoveryProgressFn,
    discovery_parent_batch_size: int = DISCOVERY_PARENT_BATCH_SIZE,
    seed_frontier: dict[str, list[str]] | None = None,
) -> None:
    if not requested_admin_levels and PLACE_TYPE_CITY not in requested_raw_types:
        return

    country_ids = countries()
    include_cities = PLACE_TYPE_CITY in requested_raw_types
    max_admin_level = (
        None if include_cities else max(requested_admin_levels, default=None)
    )

    if admin_place_types:
        _discover_admin_hierarchy_by_specific_types_incremental(
            dc_api=dc_api,
            with_retries=with_retries,
            countries=country_ids,
            admin_place_types=admin_place_types,
            include_cities=include_cities,
            emit_admin_levels=requested_admin_levels,
            max_admin_level=max_admin_level,
            emit_entities=emit_entities,
            emit_progress=emit_progress,
            discovery_parent_batch_size=discovery_parent_batch_size,
            seed_frontier=seed_frontier,
        )
        return

    _discover_admin_hierarchy_by_generic_type_incremental(
        dc_api=dc_api,
        with_retries=with_retries,
        countries=country_ids,
        include_cities=include_cities,
        emit_admin_levels=requested_admin_levels,
        max_admin_level=max_admin_level,
        emit_entities=emit_entities,
        emit_progress=emit_progress,
        discovery_parent_batch_size=discovery_parent_batch_size,
        seed_frontier=seed_frontier,
    )


def _emit_cached_level_progress(
    *,
    unit: str,
    raw_type: str,
    level: int,
    entity_count: int,
    emit_progress: DiscoveryProgressFn,
) -> None:
    """Emit start/complete progress for a level served entirely from cache."""
    emit_progress(
        UnitStart(
            unit=unit,
            raw_type=raw_type,
            level=level,
            batch_count=0,
            source_unit="cache",
        )
    )
    emit_progress(
        UnitComplete(
            unit=unit,
            raw_type=raw_type,
            level=level,
            batch_count=0,
            completed_batches=0,
            discovered_entities=entity_count,
        )
    )


def _apply_seed_frontier_prepass(
    *,
    dc_api: GeoDcApi,
    with_retries: RetryFn,
    countries: list[str],
    seed_frontier: dict[str, list[str]] | None,
    include_cities: bool,
    emit_entities: DiscoveryBatchFn,
    emit_progress: DiscoveryProgressFn,
    discovery_parent_batch_size: int,
    discovered_cities: set[str],
    discovered_admins: set[str] | None = None,
    transitive: bool = False,
) -> tuple[list[str], int, set[int]]:
    """Apply seed_frontier cache-hit emits and the country→city scan.

    Always runs the country→city scan (when include_cities) to catch cities
    parented directly under a country (Singapore, Vatican, Monaco style).
    Then walks the contiguous cached admin chain in seed_frontier, emitting
    only cached-level progress (no entity batch) and city scans per level.

    Returns (frontier, start_level, city_scanned_levels): the frontier to
    resume from, the level number to start walking, and the set of admin
    levels whose city scan has already been completed.

    ``discovered_cities`` is mutated in place (shared dedup set).
    ``discovered_admins`` is mutated in place when provided (generic-type
    callers pass their admin dedup set so cached IDs are registered).

    With ``transitive`` typed queries the country→city scan already returns
    every descendant city, so cached admin levels get no city scan.
    """
    city_scanned_levels: set[int] = set()
    if include_cities and countries:
        stream_parent_children(
            dc_api=dc_api,
            with_retries=with_retries,
            place_type=PLACE_TYPE_CITY,
            parent_places=countries,
            unit="cities",
            emit_entities=emit_entities,
            emit_progress=emit_progress,
            seen_ids=discovered_cities,
            progress=StreamProgressContext(
                raw_type=PLACE_TYPE_CITY, source_unit="countries"
            ),
            discovery_parent_batch_size=discovery_parent_batch_size,
        )
        city_scanned_levels.add(1)

    frontier: list[str] = []
    start_level = 1
    if not seed_frontier:
        return frontier, start_level, city_scanned_levels

    for cached_unit in [f"admin{i}" for i in range(1, 7)]:
        if cached_unit not in seed_frontier:
            break
        cached_level = int(cached_unit.removeprefix("admin"))
        cached_ids = seed_frontier[cached_unit]
        _emit_cached_level_progress(
            unit=cached_unit,
            raw_type=PLACE_TYPE_ADMINISTRATIVE_AREA,
            level=cached_level,
            entity_count=len(cached_ids),
            emit_progress=emit_progress,
        )
        if discovered_admins is not None:
            discovered_admins.update(cached_ids)
        if include_cities and not transitive:
            stream_parent_children(
                dc_api=dc_api,
                with_retries=with_retries,
                place_type=PLACE_TYPE_CITY,
                parent_places=cached_ids,
                unit="cities",
                emit_entities=emit_entities,
                emit_progress=emit_progress,
                seen_ids=discovered_cities,
                progress=StreamProgressContext(
                    raw_type=PLACE_TYPE_CITY,
                    source_unit=cached_unit,
                ),
                discovery_parent_batch_size=discovery_parent_batch_size,
            )
            city_scanned_levels.add(cached_level + 1)
        frontier = list(cached_ids)
        start_level = cached_level + 1

    return frontier, start_level, city_scanned_levels


def _discover_admin_hierarchy_by_specific_types_incremental(
    *,
    dc_api: GeoDcApi,
    with_retries: RetryFn,
    countries: list[str],
    admin_place_types: list[tuple[int, str]],
    include_cities: bool,
    emit_admin_levels: set[int],
    emit_entities: DiscoveryBatchFn,
    emit_progress: DiscoveryProgressFn,
    max_admin_level: int | None = None,
    discovery_parent_batch_size: int = DISCOVERY_PARENT_BATCH_SIZE,
    seed_frontier: dict[str, list[str]] | None = None,
) -> None:
    discovered_cities: set[str] = set()
    country_frontier = (
        list(seed_frontier["countries"])
        if seed_frontier and "countries" in seed_frontier
        else list(countries)
    )
    # Typed containedInPlace+ is transitive on the public graph. Looking up
    # each tier from countries also reaches places that skip a parent level.
    transitive = _supports_typed_descendants(dc_api)
    frontier, start_level, city_scanned_levels = _apply_seed_frontier_prepass(
        dc_api=dc_api,
        with_retries=with_retries,
        countries=country_frontier,
        seed_frontier=seed_frontier,
        include_cities=include_cities,
        emit_entities=emit_entities,
        emit_progress=emit_progress,
        discovery_parent_batch_size=discovery_parent_batch_size,
        discovered_cities=discovered_cities,
        discovered_admins=None,
        transitive=transitive,
    )
    if not frontier:
        frontier = list(countries)
    admin_batch_size = (
        _transitive_batch_size(discovery_parent_batch_size)
        if transitive
        else discovery_parent_batch_size
    )
    skip_levels = {level for level, _ in admin_place_types if level < start_level}

    for level, place_type in admin_place_types:
        if max_admin_level is not None and level > max_admin_level:
            break

        if level in skip_levels:
            continue

        unit = f"admin{level}"
        next_frontier = stream_parent_children(
            dc_api=dc_api,
            with_retries=with_retries,
            place_type=place_type,
            parent_places=country_frontier if transitive else frontier,
            unit=unit,
            emit_entities=emit_entities,
            emit_progress=emit_progress,
            emit_discovered=level in emit_admin_levels,
            progress=StreamProgressContext(
                raw_type=place_type,
                level=level,
                source_unit="countries"
                if transitive or level == 1
                else f"admin{level - 1}",
            ),
            discovery_parent_batch_size=admin_batch_size,
        )
        if not next_frontier:
            if transitive:
                continue
            break
        frontier = next_frontier
        # The country→city prepass already fetched every transitive city.
        if include_cities and not transitive and (level + 1) not in city_scanned_levels:
            stream_parent_children(
                dc_api=dc_api,
                with_retries=with_retries,
                place_type=PLACE_TYPE_CITY,
                parent_places=frontier,
                unit="cities",
                emit_entities=emit_entities,
                emit_progress=emit_progress,
                seen_ids=discovered_cities,
                progress=StreamProgressContext(
                    raw_type=PLACE_TYPE_CITY,
                    source_unit=unit,
                    source_level=level,
                ),
                discovery_parent_batch_size=discovery_parent_batch_size,
            )


def _discover_admin_hierarchy_by_generic_type_incremental(
    *,
    dc_api: GeoDcApi,
    with_retries: RetryFn,
    countries: list[str],
    include_cities: bool,
    emit_admin_levels: set[int],
    emit_entities: DiscoveryBatchFn,
    emit_progress: DiscoveryProgressFn,
    max_admin_level: int | None = None,
    discovery_parent_batch_size: int = DISCOVERY_PARENT_BATCH_SIZE,
    seed_frontier: dict[str, list[str]] | None = None,
) -> None:
    discovered_admins: set[str] = set()
    discovered_cities: set[str] = set()
    country_frontier = (
        list(seed_frontier["countries"])
        if seed_frontier and "countries" in seed_frontier
        else list(countries)
    )
    transitive = _supports_typed_descendants(dc_api)
    frontier, start_level, city_scanned_levels = _apply_seed_frontier_prepass(
        dc_api=dc_api,
        with_retries=with_retries,
        countries=country_frontier,
        seed_frontier=seed_frontier,
        include_cities=include_cities,
        emit_entities=emit_entities,
        emit_progress=emit_progress,
        discovery_parent_batch_size=discovery_parent_batch_size,
        discovered_cities=discovered_cities,
        discovered_admins=discovered_admins,
        transitive=transitive,
    )
    if transitive:
        _discover_generic_admins_transitively(
            dc_api=dc_api,
            with_retries=with_retries,
            countries=country_frontier,
            emit_admin_levels=emit_admin_levels,
            emit_entities=emit_entities,
            emit_progress=emit_progress,
            max_admin_level=max_admin_level,
            discovery_parent_batch_size=discovery_parent_batch_size,
            start_level=start_level,
            discovered_admins=discovered_admins,
        )
        return
    if not frontier:
        frontier = list(countries)
    level = start_level

    while frontier:
        if include_cities and level not in city_scanned_levels:
            source_unit = "countries" if level == 1 else f"admin{level - 1}"
            stream_parent_children(
                dc_api=dc_api,
                with_retries=with_retries,
                place_type=PLACE_TYPE_CITY,
                parent_places=frontier,
                unit="cities",
                emit_entities=emit_entities,
                emit_progress=emit_progress,
                seen_ids=discovered_cities,
                progress=StreamProgressContext(
                    raw_type=PLACE_TYPE_CITY,
                    source_unit=source_unit,
                ),
                discovery_parent_batch_size=discovery_parent_batch_size,
            )

        if max_admin_level is not None and level > max_admin_level:
            break

        unit = f"admin{level}"
        next_frontier = stream_parent_children(
            dc_api=dc_api,
            with_retries=with_retries,
            place_type=PLACE_TYPE_ADMINISTRATIVE_AREA,
            parent_places=frontier,
            unit=unit,
            emit_entities=emit_entities,
            emit_progress=emit_progress,
            emit_discovered=level in emit_admin_levels,
            seen_ids=discovered_admins,
            progress=StreamProgressContext(
                raw_type=PLACE_TYPE_ADMINISTRATIVE_AREA,
                level=level,
                source_unit="countries" if level == 1 else f"admin{level - 1}",
            ),
            discovery_parent_batch_size=discovery_parent_batch_size,
        )
        if not next_frontier:
            break
        frontier = next_frontier
        level += 1


def _supports_typed_descendants(dc_api: GeoDcApi) -> bool:
    return getattr(dc_api, "supports_typed_descendants", False) is True


def _transitive_batch_size(discovery_parent_batch_size: int) -> int:
    """Transitive queries return whole subtrees, so batch few countries."""
    return min(discovery_parent_batch_size, 5)


def _discover_generic_admins_transitively(
    *,
    dc_api: GeoDcApi,
    with_retries: RetryFn,
    countries: list[str],
    emit_admin_levels: set[int],
    emit_entities: DiscoveryBatchFn,
    emit_progress: DiscoveryProgressFn,
    max_admin_level: int | None,
    discovery_parent_batch_size: int,
    start_level: int,
    discovered_admins: set[str],
) -> None:
    """Tag every admin descendant of the countries with its containment depth.

    A transitive ``AdministrativeArea`` query from the countries returns every
    level at once, so the frontier depth says nothing about an entity's level.
    ``get_admin_levels`` derives it from the parent chain instead. Levels below
    ``start_level`` were served from the seed frontier and are not re-emitted.
    """
    children_by_country = with_retries(
        dc_api.get_places_by_parents,
        place_type=PLACE_TYPE_ADMINISTRATIVE_AREA,
        parent_places=countries,
        chunk_size=_transitive_batch_size(discovery_parent_batch_size),
    )
    admin_ids = sorted(
        {
            entity_id
            for child_ids in children_by_country.values()
            for entity_id in child_ids
            if entity_id not in discovered_admins
        }
    )
    if not admin_ids:
        return
    discovered_admins.update(admin_ids)
    # Every id came back from an AdministrativeArea query, which lets
    # get_admin_levels walk the parent chain without a type lookup.
    levels = with_retries(
        dc_api.get_admin_levels,
        entity_ids=admin_ids,
        entity_types=dict.fromkeys(admin_ids, PLACE_TYPE_ADMINISTRATIVE_AREA),
    )
    ids_by_level: dict[int, list[str]] = {}
    for entity_id in admin_ids:
        if (level := levels.get(entity_id)) is not None:
            ids_by_level.setdefault(level, []).append(entity_id)

    for level in sorted(ids_by_level):
        if max_admin_level is not None and level > max_admin_level:
            break
        if level < start_level:
            continue
        _emit_level_batches(
            unit=f"admin{level}",
            level=level,
            entity_ids=ids_by_level[level],
            emit_discovered=level in emit_admin_levels,
            emit_entities=emit_entities,
            emit_progress=emit_progress,
            batch_size=discovery_parent_batch_size,
        )


def _emit_level_batches(
    *,
    unit: str,
    level: int,
    entity_ids: list[str],
    emit_discovered: bool,
    emit_entities: DiscoveryBatchFn,
    emit_progress: DiscoveryProgressFn,
    batch_size: int,
) -> None:
    """Emit one admin level's already-fetched ids with the usual progress events."""
    batches = list(chunk_list(entity_ids, batch_size))
    raw_type = PLACE_TYPE_ADMINISTRATIVE_AREA
    emit_progress(
        UnitStart(
            unit=unit,
            raw_type=raw_type,
            level=level,
            source_unit="countries",
            batch_count=len(batches),
        )
    )
    total = 0
    for batch_index, batch in enumerate(batches, start=1):
        total += len(batch)
        if emit_discovered:
            emit_entities(
                unit,
                batch,
                UnitBatch(
                    unit=unit,
                    raw_type=raw_type,
                    level=level,
                    source_unit="countries",
                    batch_index=batch_index,
                    batch_count=len(batches),
                    discovered_in_batch=len(batch),
                    discovered_total=total,
                ),
            )
    emit_progress(
        UnitComplete(
            unit=unit,
            raw_type=raw_type,
            level=level,
            source_unit="countries",
            batch_count=len(batches),
            completed_batches=len(batches),
            discovered_entities=total,
        )
    )
