"""Tests for GeoDcApi node-value parsing behaviour."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

from resolvekit.builder.sources.datacommons.client import DataCommons
from resolvekit.builder.sources.datacommons.constants import TYPE_OF_PROPERTY
from resolvekit.builder.sources.datacommons.geo.dc_api import GeoDcApi
from resolvekit.builder.sources.datacommons.node import walk_type_families


class _FakeRuntime:
    def __init__(self, payload):
        self._payload = payload

    def fetch_property_values(self, entity_ids, properties, chunk_size=1000, **kwargs):
        _ = (entity_ids, properties, chunk_size, kwargs)
        return self._payload


def test_get_entity_types_reads_dcid_when_value_missing() -> None:
    runtime = _FakeRuntime(
        {
            "country/USA": {
                TYPE_OF_PROPERTY: [SimpleNamespace(dcid="Country")],
            }
        }
    )
    api = GeoDcApi(cast(DataCommons, runtime))

    result = api.get_entity_types(["country/USA"])

    assert result == {"country/USA": "Country"}


def test_get_entity_types_reads_value_when_present() -> None:
    runtime = _FakeRuntime(
        {
            "region/NAM": {
                TYPE_OF_PROPERTY: [SimpleNamespace(value="GeoRegion", dcid="Ignored")],
            }
        }
    )
    api = GeoDcApi(cast(DataCommons, runtime))

    result = api.get_entity_types(["region/NAM"])

    assert result == {"region/NAM": "GeoRegion"}


def test_get_entity_types_prefers_most_specific_geo_type() -> None:
    runtime = _FakeRuntime(
        {
            "region/EU": {
                TYPE_OF_PROPERTY: [
                    SimpleNamespace(value="Place"),
                    SimpleNamespace(value="GeoRegion"),
                    SimpleNamespace(value="ContinentalUnion"),
                ],
                "subClassOf": [],
            },
            "GeoRegion": {
                "subClassOf": [SimpleNamespace(value="ContinentalUnion")],
            },
            "AdministrativeArea": {"subClassOf": []},
        }
    )
    api = GeoDcApi(cast(DataCommons, runtime))

    result = api.get_entity_types(["region/EU"])

    assert result == {"region/EU": "ContinentalUnion"}


def test_get_admin_levels_uses_direct_administrative_area_suffixes() -> None:
    runtime = _FakeRuntime({})
    api = GeoDcApi(cast(DataCommons, runtime))

    result = api.get_admin_levels(
        ["admin/CA", "admin/SF"],
        entity_types={
            "admin/CA": "AdministrativeArea1",
            "admin/SF": "AdministrativeArea2",
        },
        parents_by_entity={},
    )

    assert result == {
        "admin/CA": 1,
        "admin/SF": 2,
    }


def test_walk_type_families_stops_on_cycles() -> None:
    graph = {
        "GeoRegion": ["ContinentalUnion"],
        "ContinentalUnion": ["GeoRegion"],
    }

    depths, families = walk_type_families(
        roots=["GeoRegion"],
        fetch_children=lambda raw_type: graph.get(raw_type, []),
    )

    assert depths == {
        "GeoRegion": 0,
        "ContinentalUnion": 1,
    }
    assert families == {
        "GeoRegion": "GeoRegion",
        "ContinentalUnion": "GeoRegion",
    }


def test_country_takes_precedence_over_administrative_types() -> None:
    runtime = _FakeRuntime(
        {
            "country/GUF": {
                TYPE_OF_PROPERTY: [
                    "AdministrativeArea1",
                    "AdministrativeArea2",
                    "Country",
                ]
            },
            "AdministrativeArea": {
                "subClassOf": ["AdministrativeArea1", "AdministrativeArea2", "Country"]
            },
        }
    )
    api = GeoDcApi(cast(DataCommons, runtime))
    assert api.get_entity_types(["country/GUF"])["country/GUF"] == "Country"
    assert api.get_source_class_family("Country") == "Country"


def test_country_specific_codes_win_regardless_of_property_order() -> None:
    runtime = _FakeRuntime(
        {
            "country/GUF": {
                "isoCode": ["FR-GF"],
                "countryNumericCode": ["254"],
                "countryAlpha2Code": ["GF"],
            },
            "country/ALB": {
                "countryNumericCode": ["8"],
                "countryNumeric3Code": ["008"],
            },
        }
    )
    api = GeoDcApi(cast(DataCommons, runtime))
    codes = api.get_codes(["country/GUF", "country/ALB"])
    assert codes["country/GUF"][0]["code_value"] == "GF"
    assert codes["country/ALB"][0]["code_value"] == "008"


def test_fallback_names_reject_identifiers_and_conflicting_labels() -> None:
    payload = {
        "a": {"nameWithLanguage": [SimpleNamespace(value="南岗村@zh-cn"), "南岗村@zh"]},
        "b": {"nameWithLanguage": ["First@fr", "Second@de"]},
        "c": {"name": ["c"], "nameWithLanguage": ["c@ar", "broken", "@fr", "London@?"]},
        "d": {"nameWithLanguage": ["الرياض@ar", "Riyadh@en"]},
        "e": {"name": ["Cairo"], "nameWithLanguage": ["القاهرة@ar"]},
        "f": {"name": ["One", "Two"]},
        "g": {"nameWithLanguage": ["الرياض@ar"]},
    }
    api = GeoDcApi(cast(DataCommons, _FakeRuntime(payload)))
    rows = api.get_fallback_names(list(payload))
    assert {key: (row.value, row.language) for key, row in rows.items()} == {
        "a": ("南岗村", "zh"),
        "d": ("Riyadh", "en"),
        "e": ("Cairo", "en"),
        "g": ("الرياض", "ar"),
    }


def test_agreeing_english_variants_can_supply_a_missing_label() -> None:
    api = GeoDcApi(
        cast(
            DataCommons,
            _FakeRuntime(
                {
                    "a": {
                        "nameWithLanguage": [
                            "Makarti@en-ca",
                            "Makarti@en-gb",
                            "Other@id",
                        ]
                    }
                }
            ),
        )
    )
    name = api.get_fallback_names(["a"])["a"]
    assert (name.value, name.language) == ("Makarti", "en-ca")


@pytest.mark.parametrize(
    ("children", "expected"),
    [
        (["country/FRA"], ["country/CSK", "country/DDR", "country/FRA"]),
        ([], None),
    ],
)
def test_earth_countries_add_supplements_only_to_a_nonempty_answer(
    children: list[str], expected: list[str] | None
) -> None:
    runtime = SimpleNamespace(fetch_place_children=lambda **_kwargs: list(children))
    api = GeoDcApi(cast(DataCommons, runtime))

    if expected is None:
        with pytest.raises(RuntimeError):
            api.get_places(place_type="Country", parent_place="Earth")
        return
    assert set(expected) < set(
        api.get_places(place_type="Country", parent_place="Earth")
    )
