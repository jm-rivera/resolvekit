"""Tests for the links from places to their countries."""

from resolvekit.builder.country_links import country_links


def test_a_place_gets_the_nearest_country_above_it() -> None:
    parents = {
        "country/GLP": ["country/FRA"],
        "department": ["country/GLP"],
        "commune": ["department", "union"],
        "ward": ["loop", "commune"],
        "loop": ["ward"],
        "border": ["department", "province"],
        "province": ["country/BEL"],
        "lost": ["absent"],
    }
    places = [place for place in parents if not place.startswith("country/")]

    links = country_links(
        places, parents=parents, countries={"country/GLP", "country/FRA", "country/BEL"}
    )

    assert sorted(links) == [
        ("border", "country/BEL"),
        ("border", "country/GLP"),
        ("commune", "country/GLP"),
        ("loop", "country/GLP"),
        ("ward", "country/GLP"),
    ]
