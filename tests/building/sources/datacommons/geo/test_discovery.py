"""Tests for geo discovery: the functions and the adapter that calls them."""

from __future__ import annotations

import pytest

from resolvekit.builder.sources.datacommons.geo import DataCommonsGeoSourceAdapter
from resolvekit.builder.sources.datacommons.geo.discovery import (
    discover_entities,
    discover_entities_filtered,
    discover_entities_filtered_incremental,
)
from resolvekit.builder.sources.datacommons.geo.mappings import UN_REGION_DCID
from resolvekit.builder.sources.discovery_events import (
    BatchComplete,
    DomainComplete,
    DomainStart,
    UnitBatch,
    UnitComplete,
    UnitStart,
)

from ._stubs import (
    EventCapture,
    StubGeoDcApi,
    make_geo_fixture,
    noop_with_retries,
)

_ALL_COUNTRIES = {"country/USA"}
_ALL_REGIONS = {"region/Americas", UN_REGION_DCID}
_ALL_ADMIN1 = {"admin1/CA", "admin1/NY"}
_ALL_ADMIN2 = {"admin2/SF", "admin2/LA", "admin2/NYC"}
_ALL_CITIES = {"city/SanFrancisco", "city/NewYork", "city/DistrictOfColumbia"}
_CUSTOM_CHILD_TYPES = {"borough/Manhattan"}

_FULL_UNIVERSE = (
    _ALL_COUNTRIES
    | _ALL_REGIONS
    | _ALL_ADMIN1
    | _ALL_ADMIN2
    | _ALL_CITIES
    | _CUSTOM_CHILD_TYPES
)


def test_discover_entities_returns_full_unfiltered_universe() -> None:
    """The result is sorted and deduplicated. It covers geo regions, UN_REGION_DCID,
    countries, the admin hierarchy, cities and custom child types.
    """
    dc_api = make_geo_fixture()

    result = discover_entities(
        dc_api=dc_api,
        with_retries=noop_with_retries,
    )

    assert isinstance(result, list)
    assert result == sorted(result), "result must be globally sorted"
    assert len(result) == len(set(result)), "result must be deduplicated"
    assert set(result) == _FULL_UNIVERSE


def test_discover_entities_includes_custom_child_types_under_countries() -> None:
    """Children of countries with other DC types, such as BoroughNYCType, are included."""
    dc_api = make_geo_fixture()

    result = discover_entities(
        dc_api=dc_api,
        with_retries=noop_with_retries,
    )

    assert _CUSTOM_CHILD_TYPES.issubset(set(result)), (
        f"Expected custom child entities {_CUSTOM_CHILD_TYPES} in result, got {result}"
    )


def test_discover_entities_filtered_returns_same_as_collected_incremental() -> None:
    """The filtered call and the collected incremental emits return the same set."""
    dc_api_a = make_geo_fixture()
    dc_api_b = make_geo_fixture()

    filtered_result = discover_entities_filtered(
        dc_api=dc_api_a,
        with_retries=noop_with_retries,
        include_entity_types=["geo.admin1"],
        include_relation_targets=False,
    )

    collected: list[str] = []
    discover_entities_filtered_incremental(
        dc_api=dc_api_b,
        with_retries=noop_with_retries,
        include_entity_types=["geo.admin1"],
        include_relation_targets=False,
        emit_entities=lambda _unit, ids, _meta: collected.extend(ids),
        emit_progress=lambda _payload: None,
    )
    incremental_result = sorted(set(collected))

    assert filtered_result == incremental_result


def test_discover_entities_filtered_empty_types_falls_back_to_unfiltered() -> None:
    """include_entity_types=[] discovers everything, like discover_entities."""
    dc_api_a = make_geo_fixture()
    dc_api_b = make_geo_fixture()

    full = discover_entities(
        dc_api=dc_api_a,
        with_retries=noop_with_retries,
    )
    filtered_empty = discover_entities_filtered(
        dc_api=dc_api_b,
        with_retries=noop_with_retries,
        include_entity_types=[],
        include_relation_targets=False,
    )

    assert set(filtered_empty) == set(full)


def test_discover_entities_filtered_incremental_event_sequence() -> None:
    """The progress events of a multi-batch admin1 run.

    domain_start is first and domain_complete last. For each batch index,
    batch_complete arrives before unit_batch.
    """
    dc_api = make_geo_fixture()
    cap = EventCapture()

    discover_entities_filtered_incremental(
        dc_api=dc_api,
        with_retries=noop_with_retries,
        include_entity_types=["geo.admin1"],
        include_relation_targets=False,
        emit_entities=cap.emit_entities,
        emit_progress=cap.emit_progress,
        discovery_parent_batch_size=1,
    )

    progress = cap.progress_events()

    assert isinstance(progress[0], DomainStart)
    assert isinstance(progress[-1], DomainComplete)

    domain_start = progress[0]
    assert isinstance(domain_start, DomainStart)
    assert hasattr(domain_start, "requested_entity_types")
    assert hasattr(domain_start, "include_relation_targets")

    domain_complete = progress[-1]
    assert isinstance(domain_complete, DomainComplete)
    assert hasattr(domain_complete, "requested_entity_types")

    unit_start_events = [p for p in progress if isinstance(p, UnitStart)]
    admin1_start = next((p for p in unit_start_events if p.unit == "admin1"), None)
    assert admin1_start is not None, "Expected unit_start for admin1"
    assert hasattr(admin1_start, "batch_count")

    unit_complete_events = [p for p in progress if isinstance(p, UnitComplete)]
    admin1_complete = next(
        (p for p in unit_complete_events if p.unit == "admin1"), None
    )
    assert admin1_complete is not None, "Expected unit_complete for admin1"
    assert hasattr(admin1_complete, "batch_count")
    assert hasattr(admin1_complete, "completed_batches")
    assert hasattr(admin1_complete, "discovered_entities")

    batch_complete_events = [
        p for p in progress if isinstance(p, BatchComplete) and p.unit == "admin1"
    ]
    assert len(batch_complete_events) >= 1

    for bce in batch_complete_events:
        assert hasattr(bce, "batch_index")
        assert hasattr(bce, "completed_batches")
        assert hasattr(bce, "batch_count")

    entity_events = cap.entity_events()
    admin1_entity_events = [e for e in entity_events if e[0] == "admin1"]
    assert len(admin1_entity_events) >= 1

    for _unit, _ids, meta in admin1_entity_events:
        assert isinstance(meta, UnitBatch)
        assert hasattr(meta, "batch_index")
        assert hasattr(meta, "batch_count")
        assert hasattr(meta, "discovered_in_batch")
        assert hasattr(meta, "discovered_total")

    all_events_linear = cap.events
    batch_complete_positions = {
        ev[1].batch_index: idx
        for idx, ev in enumerate(all_events_linear)
        if ev[0] == "progress"
        and isinstance(ev[1], BatchComplete)
        and ev[1].unit == "admin1"
    }
    unit_batch_positions = {
        ev[3].batch_index: idx
        for idx, ev in enumerate(all_events_linear)
        if ev[0] == "entities"
        and isinstance(ev[3], UnitBatch)
        and ev[3].unit == "admin1"
    }
    for batch_idx in set(batch_complete_positions) & set(unit_batch_positions):
        assert batch_complete_positions[batch_idx] < unit_batch_positions[batch_idx], (
            f"batch_complete for batch_index={batch_idx} must precede "
            f"unit_batch for the same index (parallel-callback ordering)"
        )

    emitted_admin1_ids = {
        entity_id for _unit, ids, _meta in admin1_entity_events for entity_id in ids
    }
    assert emitted_admin1_ids == _ALL_ADMIN1


def test_discover_entities_filtered_incremental_with_seed_frontier_skips_cached_levels_specific_types() -> (
    None
):
    """A level in seed_frontier is a cache hit on the specific-types path.

    admin1 reports source_unit="cache" and batch_count=0 and emits no entities.
    admin2 discovery still runs. PLACE_TYPES_SPECIFIC routes through
    _discover_admin_hierarchy_by_specific_types_incremental.
    """
    dc_api = make_geo_fixture()  # specific types
    cap = EventCapture()

    seed = {
        "countries": ["country/USA"],
        "admin1": ["admin1/CA", "admin1/NY"],
    }

    discover_entities_filtered_incremental(
        dc_api=dc_api,
        with_retries=noop_with_retries,
        include_entity_types=["geo.admin1", "geo.admin2"],
        include_relation_targets=False,
        emit_entities=cap.emit_entities,
        emit_progress=cap.emit_progress,
        seed_frontier=seed,
        discovery_parent_batch_size=1,
    )

    progress = cap.progress_events()

    admin1_start = next(
        (p for p in progress if isinstance(p, UnitStart) and p.unit == "admin1"),
        None,
    )
    assert admin1_start is not None, "Expected unit_start for admin1"
    assert admin1_start.source_unit == "cache", (
        f"Expected source_unit='cache', got {admin1_start.source_unit!r}"
    )
    assert admin1_start.batch_count == 0, (
        f"Expected batch_count=0, got {admin1_start.batch_count!r}"
    )

    admin1_entity_events = [ev for ev in cap.entity_events() if ev[0] == "admin1"]
    assert admin1_entity_events == []

    admin2_entity_events = [ev for ev in cap.entity_events() if ev[0] == "admin2"]
    emitted_admin2 = {eid for _u, ids, _m in admin2_entity_events for eid in ids}
    assert emitted_admin2 == _ALL_ADMIN2, (
        f"admin2 entities should still be discovered, got {emitted_admin2}"
    )


def test_discover_entities_filtered_incremental_with_seed_frontier_skips_cached_levels_generic_type() -> (
    None
):
    """The same seed_frontier contract on the generic-type path (AdministrativeArea)."""
    dc_api = make_geo_fixture(use_generic_types=True)
    cap = EventCapture()

    seed = {
        "countries": ["country/USA"],
        "admin1": ["admin1/CA", "admin1/NY"],
    }

    discover_entities_filtered_incremental(
        dc_api=dc_api,
        with_retries=noop_with_retries,
        include_entity_types=["geo.admin1", "geo.admin2"],
        include_relation_targets=False,
        emit_entities=cap.emit_entities,
        emit_progress=cap.emit_progress,
        seed_frontier=seed,
        discovery_parent_batch_size=1,
    )

    progress = cap.progress_events()

    admin1_start = next(
        (p for p in progress if isinstance(p, UnitStart) and p.unit == "admin1"),
        None,
    )
    assert admin1_start is not None, "Expected unit_start for admin1"
    assert admin1_start.source_unit == "cache", (
        f"Expected source_unit='cache', got {admin1_start.source_unit!r}"
    )
    assert admin1_start.batch_count == 0

    admin1_entity_events = [ev for ev in cap.entity_events() if ev[0] == "admin1"]
    assert admin1_entity_events == []

    admin2_entity_events = [ev for ev in cap.entity_events() if ev[0] == "admin2"]
    emitted_admin2 = {eid for _u, ids, _m in admin2_entity_events for eid in ids}
    assert emitted_admin2 == _ALL_ADMIN2


def test_discover_entities_filtered_incremental_emit_discovered_flag() -> None:
    """With only geo.admin2 requested, admin1 is walked but not emitted."""
    dc_api = make_geo_fixture()
    cap = EventCapture()

    discover_entities_filtered_incremental(
        dc_api=dc_api,
        with_retries=noop_with_retries,
        include_entity_types=["geo.admin2"],
        include_relation_targets=False,
        emit_entities=cap.emit_entities,
        emit_progress=cap.emit_progress,
        discovery_parent_batch_size=1,
    )

    admin1_entity_events = [ev for ev in cap.entity_events() if ev[0] == "admin1"]
    assert admin1_entity_events == [], (
        "admin1 entities must not be emitted when only geo.admin2 is requested"
    )

    admin2_entity_events = [ev for ev in cap.entity_events() if ev[0] == "admin2"]
    emitted_admin2 = {eid for _u, ids, _m in admin2_entity_events for eid in ids}
    assert emitted_admin2 == _ALL_ADMIN2, (
        f"Expected admin2 entities {_ALL_ADMIN2}, got {emitted_admin2}"
    )

    progress = cap.progress_events()
    admin1_start = next(
        (p for p in progress if isinstance(p, UnitStart) and p.unit == "admin1"),
        None,
    )
    assert admin1_start is not None, (
        "admin1 unit_start should exist even when emit_discovered=False"
    )


def test_discover_entities_filtered_incremental_admin_specific_vs_generic_parity() -> (
    None
):
    """The specific-types and generic-type admin paths emit the same entity IDs."""
    dc_api_specific = make_geo_fixture(use_generic_types=False)
    dc_api_generic = make_geo_fixture(use_generic_types=True)

    types = ["geo.admin1", "geo.admin2", "geo.city"]

    collected_specific: list[str] = []
    collected_generic: list[str] = []

    discover_entities_filtered_incremental(
        dc_api=dc_api_specific,
        with_retries=noop_with_retries,
        include_entity_types=types,
        include_relation_targets=False,
        emit_entities=lambda _u, ids, _m: collected_specific.extend(ids),
        emit_progress=lambda _p: None,
        discovery_parent_batch_size=1,
    )
    discover_entities_filtered_incremental(
        dc_api=dc_api_generic,
        with_retries=noop_with_retries,
        include_entity_types=types,
        include_relation_targets=False,
        emit_entities=lambda _u, ids, _m: collected_generic.extend(ids),
        emit_progress=lambda _p: None,
        discovery_parent_batch_size=1,
    )

    specific_set = set(collected_specific)
    generic_set = set(collected_generic)

    assert specific_set == generic_set, (
        f"Specific-types path and generic-type path must emit identical entity "
        f"sets.\n  Specific only: {specific_set - generic_set}\n"
        f"  Generic only: {generic_set - specific_set}"
    )
    assert _ALL_ADMIN1.issubset(specific_set)
    assert _ALL_ADMIN2.issubset(specific_set)
    assert _ALL_CITIES.issubset(specific_set)


def test_transitive_country_queries_reach_admin5_with_no_admin4() -> None:
    class TransitiveApi(StubGeoDcApi):
        supports_typed_descendants = True

    api = TransitiveApi(
        place_types=[f"AdministrativeArea{i}" for i in range(1, 6)],
        geo_region_types=[],
        root_children={"Country": ["country/CMR"]},
        children_by_parent={("AdministrativeArea5", "country/CMR"): ["maroua"]},
    )
    result = discover_entities_filtered(
        dc_api=api,
        with_retries=noop_with_retries,
        include_entity_types=["geo.admin5"],
        include_relation_targets=False,
    )
    assert result == ["maroua"]


def _recording_transitive_api(
    *,
    place_types: list[str],
    children_by_parent: dict[tuple[str, str], list[str]],
    admin_levels: dict[str, int] | None = None,
):
    class RecordingTransitiveApi(StubGeoDcApi):
        supports_typed_descendants = True

        def __init__(self, **kwargs) -> None:
            super().__init__(**kwargs)
            self.requests: list[tuple[str, tuple[str, ...]]] = []

        def get_places_by_parents(self, *, place_type, parent_places, **kwargs):
            self.requests.append((place_type, tuple(parent_places)))
            return super().get_places_by_parents(
                place_type=place_type, parent_places=parent_places, **kwargs
            )

        def get_admin_levels(self, *, entity_ids, entity_types=None):
            levels = admin_levels or {}
            return {i: levels[i] for i in entity_ids if i in levels}

    return RecordingTransitiveApi(
        place_types=place_types,
        geo_region_types=[],
        root_children={"Country": ["country/USA"]},
        children_by_parent=children_by_parent,
    )


def test_transitive_walk_scans_cities_once_from_countries() -> None:
    api = _recording_transitive_api(
        place_types=["AdministrativeArea1", "AdministrativeArea2", "City"],
        children_by_parent={
            ("AdministrativeArea1", "country/USA"): ["admin1/CA"],
            ("AdministrativeArea2", "country/USA"): ["admin2/SF"],
            ("City", "country/USA"): ["city/SanFrancisco"],
        },
    )
    result = discover_entities_filtered(
        dc_api=api,
        with_retries=noop_with_retries,
        include_entity_types=["geo.admin2", "geo.city"],
        include_relation_targets=False,
    )
    assert set(result) == {"admin2/SF", "city/SanFrancisco"}
    city_requests = [parents for kind, parents in api.requests if kind == "City"]
    assert city_requests == [("country/USA",)]


def test_transitive_generic_walk_tags_each_admin_by_depth() -> None:
    api = _recording_transitive_api(
        place_types=["AdministrativeArea"],
        children_by_parent={
            ("AdministrativeArea", "country/USA"): ["admin1/CA", "admin2/SF"],
        },
        admin_levels={"admin1/CA": 1, "admin2/SF": 2},
    )
    cap = EventCapture()
    discover_entities_filtered_incremental(
        dc_api=api,
        with_retries=noop_with_retries,
        include_entity_types=["geo.admin2"],
        include_relation_targets=False,
        emit_entities=cap.emit_entities,
        emit_progress=cap.emit_progress,
    )
    assert [(unit, ids) for unit, ids, _meta in cap.entity_events()] == [
        ("admin2", ["admin2/SF"])
    ]
    assert api.requests == [("AdministrativeArea", ("country/USA",))]


@pytest.mark.parametrize(
    "discover",
    [
        lambda adapter: adapter.discover_entities("geo"),
        lambda adapter: adapter.discover_entities_filtered(
            "geo", ["geo.region", "geo.admin2", "geo.city"], False
        ),
        lambda adapter: adapter.discover_entities_filtered_incremental(
            "geo",
            include_entity_types=["geo.region", "geo.admin2", "geo.city"],
            include_relation_targets=False,
            emit_entities=lambda _unit, _ids, _metadata: None,
            emit_progress=lambda _event: None,
        ),
        lambda adapter: adapter.inspect_domain(
            "geo", include_entity_types=[], include_relation_targets=False
        ),
        lambda adapter: adapter.inspect_domain(
            "geo",
            include_entity_types=["geo.region", "geo.admin2", "geo.city"],
            include_relation_targets=False,
        ),
    ],
    ids=["full", "filtered", "incremental", "inspect-full", "inspect-filtered"],
)
def test_every_geo_path_uses_the_adapters_parent_batch_size(discover) -> None:
    chunk_sizes: list[int] = []

    class RecordingApi(StubGeoDcApi):
        def get_places_by_parents(self, *, chunk_size, **kwargs):
            chunk_sizes.append(chunk_size)
            return super().get_places_by_parents(chunk_size=chunk_size, **kwargs)

        def get_entity_types(self, entity_ids):
            return {}

        def get_parents(self, entity_ids):
            return {}

        def get_admin_levels(self, entity_ids, **kwargs):
            return {}

    fixture = make_geo_fixture()
    adapter = DataCommonsGeoSourceAdapter(discovery_parent_batch_size=7)
    adapter._dc_api = RecordingApi(
        place_types=fixture.get_place_types(),
        geo_region_types=fixture.get_geo_region_types(),
        root_children=fixture._root_children,
        children_by_parent=fixture._children_by_parent,
    )

    discover(adapter)

    assert set(chunk_sizes) == {7}
