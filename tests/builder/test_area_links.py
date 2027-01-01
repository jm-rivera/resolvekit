"""Tests for the links that a pack has above its places."""

from resolvekit.builder.area_links import areas_above


def test_every_area_above_a_place_is_found_once_and_no_country() -> None:
    parents = {
        "province": ["country/CAN"],
        "district": ["province", "statistical"],
        "statistical": ["district"],
        "town": ["district"],
        "suburb": ["town", "absent"],
        "elsewhere": ["country/CAN"],
    }

    above = areas_above(["suburb", "town"], parents=parents)

    assert above == {"district", "statistical", "province"}
