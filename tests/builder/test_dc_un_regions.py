"""Data Commons geo discovery includes second-level UN M.49 subregions.

For GeoRegion, discover_geo_region_entities follows the first-level regions with
get_places_by_parents to find subregions such as "Western Europe".
"""

from unittest.mock import MagicMock

import pytest

from resolvekit.builder.sources.datacommons.geo.mappings import (
    DISCOVERY_MAX_WORKERS,
    DISCOVERY_PARENT_BATCH_SIZE,
    PLACE_TYPE_GEO_REGION,
)


def _make_with_retries():  # type: ignore[no-untyped-def]

    def with_retries(fn, **kwargs):  # type: ignore[no-untyped-def]
        return fn(**kwargs)

    return with_retries


@pytest.mark.unit
def test_discover_geo_region_entities_includes_subregions() -> None:
    from resolvekit.builder.sources.datacommons.geo._geo_regions import (
        discover_geo_region_entities,
    )

    dc_api = MagicMock()
    first_level = ["region/Europe", "region/Asia"]
    dc_api.get_places.return_value = first_level
    dc_api.get_places_by_parents.return_value = {
        "region/Europe": ["region/WesternEurope", "region/NorthernEurope"],
        "region/Asia": ["region/EasternAsia"],
    }

    result = discover_geo_region_entities(
        dc_api=dc_api,
        with_retries=_make_with_retries(),
        discovery_parent_batch_size=DISCOVERY_PARENT_BATCH_SIZE,
        raw_type=PLACE_TYPE_GEO_REGION,
    )

    assert "region/Europe" in result
    assert "region/Asia" in result
    assert "region/WesternEurope" in result
    assert "region/NorthernEurope" in result
    assert "region/EasternAsia" in result

    dc_api.get_places_by_parents.assert_called_once()
    call_kwargs = dc_api.get_places_by_parents.call_args.kwargs
    assert call_kwargs["place_type"] == PLACE_TYPE_GEO_REGION
    assert set(call_kwargs["parent_places"]) == set(first_level)
    assert call_kwargs["chunk_size"] == DISCOVERY_PARENT_BATCH_SIZE
    assert call_kwargs["max_workers"] == DISCOVERY_MAX_WORKERS


@pytest.mark.unit
def test_discover_geo_region_entities_skips_subregion_call_when_empty() -> None:
    from resolvekit.builder.sources.datacommons.geo._geo_regions import (
        discover_geo_region_entities,
    )

    dc_api = MagicMock()
    dc_api.get_places.return_value = []
    dc_api.get_entities_by_type.return_value = []

    discover_geo_region_entities(
        dc_api=dc_api,
        with_retries=_make_with_retries(),
        discovery_parent_batch_size=DISCOVERY_PARENT_BATCH_SIZE,
        raw_type=PLACE_TYPE_GEO_REGION,
    )

    dc_api.get_places_by_parents.assert_not_called()


@pytest.mark.unit
def test_discover_geo_region_entities_non_geo_region_skips_subregion_call() -> None:
    from resolvekit.builder.sources.datacommons.geo._geo_regions import (
        discover_geo_region_entities,
    )

    dc_api = MagicMock()
    dc_api.get_places.return_value = ["region/SomeOtherRegion"]

    discover_geo_region_entities(
        dc_api=dc_api,
        with_retries=_make_with_retries(),
        discovery_parent_batch_size=DISCOVERY_PARENT_BATCH_SIZE,
        raw_type="SomeOtherPlaceType",
    )

    dc_api.get_places_by_parents.assert_not_called()
