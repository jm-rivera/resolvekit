"""A text that names a place and the area around it, such as "Munich, Bavaria"."""

import json
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from importlib.resources import files
from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE
from resolvekit.builder.sqlite import rebuild_fts
from resolvekit.builder.utils import sha256_file

# ID, type, name, area around it, other names.
_PLACES = [
    ("massachusetts", "geo.admin1", "Massachusetts", "country/USA", ()),
    ("boston", "geo.city", "Boston", "massachusetts", ("Boston, MA",)),
    ("boston-village", "geo.admin4", "Boston", "country/USA", ()),
    ("bolton", "geo.city", "Bolton", "massachusetts", ("Bolton, Massachusetts",)),
    ("texas", "geo.admin1", "Texas", "country/USA", ()),
    ("fort-worth", "geo.city", "Fort Worth", "texas", ("Fort Worth, TX",)),
    ("paris-tx", "geo.city", "Paris", "texas", ("Paris, TX",)),
    ("georgia", "geo.admin1", "Georgia", "country/USA", ()),
    ("atlanta", "geo.city", "Atlanta", "georgia", ()),
    ("tbilisi", "geo.city", "Tbilisi", "country/GEO", ()),
    ("bavaria", "geo.admin1", "Bavaria", "country/DEU", ()),
    ("munich", "geo.city", "Munich", "bavaria", ()),
    ("berlin", "geo.admin1", "Berlin", "country/DEU", ("State of Berlin",)),
    ("berlin-nh", "geo.city", "Berlin", "country/USA", ()),
    ("new-york", "geo.admin1", "New York", "country/USA", ()),
    ("new-york-city", "geo.city", "New York", "new-york", ()),
    ("bayamón", "geo.admin2", "Bayamón Municipio", "texas", ("Bayamón, Texas",)),
    ("bayamón-town", "geo.city", "Bayamón", "bayamón", ()),
    ("berlin-la", "geo.city", "Berlin", "country/USA", ("Berlin, LA",)),
    ("seoul", "geo.city", "Seoul", "country/KOR", ()),
    ("iowa", "geo.admin1", "Iowa", "country/USA", ("State of Iowa",)),
    ("iowa-city", "geo.city", "Iowa City", "iowa", ("Iowa City, Iowa",)),
    ("victoria-county", "geo.admin2", "Victoria County", "texas", ()),
    ("victoria-tx", "geo.city", "Victoria", "victoria-county", ()),
]


_DATA = Path(str(files("resolvekit"))) / "_data"


@pytest.fixture(scope="module")
def pack(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A pack with the countries and the places above."""
    pack = tmp_path_factory.mktemp("places") / "pack"
    shutil.copytree(_DATA / "geo/countries", pack)
    normalize = TextNormalizer(GEO_NORMALIZATION_PROFILE).normalize
    with closing(sqlite3.connect(pack / "entities.sqlite")) as db, db:
        for key, kind, name, area, others in _PLACES:
            db.execute(
                "INSERT INTO entities VALUES (?, ?, ?, ?, NULL, NULL, ?)",
                (
                    key,
                    kind,
                    name,
                    normalize(name),
                    "{}",
                ),
            )
            db.executemany(
                "INSERT INTO names VALUES (?, ?, ?, ?, 'en', '', ?)",
                [
                    (key, "canonical", name, normalize(name), 1),
                    *((key, "alias", other, normalize(other), 0) for other in others),
                ],
            )
            db.execute(
                "INSERT INTO relations VALUES (?, 'contained_in', ?, NULL, NULL)",
                (key, area),
            )
        db.executemany(
            "UPDATE entities SET attrs_json = ? WHERE entity_id = ?",
            [('{"prominence": 0.9}', "iowa"), ('{"prominence": 0.1}', "iowa-city")],
        )
    rebuild_fts(pack / "entities.sqlite")
    metadata = json.loads((pack / "metadata.json").read_text())
    metadata["checksums"]["sqlite"] = sha256_file(pack / "entities.sqlite")
    (pack / "metadata.json").write_text(json.dumps(metadata))
    return pack


@pytest.fixture(scope="module")
def places(pack: Path) -> Iterator[Resolver]:
    with Resolver.from_datapacks(
        datapack_paths=[pack, _DATA / "org/institutions"], warm=False
    ) as resolver:
        yield resolver


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Munich, Bavaria", "munich"),
        ("munich, germany", "munich"),
        ("Munich, Bavaria, Germany", "munich"),
        ("Paris, Texas, USA", "paris-tx"),
        ("Paris, TX, USA", "paris-tx"),
        ("Seoul, Korea, Republic of", "seoul"),
        # Any area with the name can hold the place.
        ("Atlanta, Georgia", "atlanta"),
        ("Tbilisi, Georgia", "tbilisi"),
        # "Bolton, Massachusetts" is stored, and two letters away.
        ("Boston, Massachusetts", "boston"),
        ("Georgia, United States", "georgia"),
        # A city can be its own area.
        ("Berlin, Berlin", "berlin"),
        ("Berlin, State of Berlin", "berlin"),
        ("New York, New York", "new-york-city"),
        ("State of Iowa, Iowa", "iowa"),
        ("Victoria County, Victoria", "victoria-county"),
        # Without the comma, with a postcode and with a short word.
        ("FORT WORTH TX", "fort-worth"),
        ("Ft. Worth, TX", "fort-worth"),
        ("Ft Worth Texas 76102-1234", "fort-worth"),
        ("Ft. Worth, Texas", "fort-worth"),
        # "la" is an article in other names.
        ("Berlin, LA", "berlin-la"),
    ],
)
def test_the_place_inside_the_area_is_found(
    places: Resolver, text: str, expected: str
) -> None:
    result = places.resolve(text)
    assert result.entity_id == expected
    assert not result.is_spelling_correction


def test_a_city_is_not_the_better_known_state_of_its_name(
    pack: Path, tmp_path: Path
) -> None:
    # Prominence counts only in the package's own data, or a copy that says so.
    copy = tmp_path / "pack"
    shutil.copytree(pack, copy)
    metadata = json.loads((copy / "metadata.json").read_text())
    (copy / "metadata.json").write_text(json.dumps(metadata | {"shipped": True}))
    with Resolver.from_datapacks(datapack_paths=[copy], warm=False) as resolver:
        assert resolver.resolve_id("Iowa City, Iowa") == "iowa-city"


@pytest.mark.parametrize(
    "text",
    [
        "Munich, Texas",
        "Munich, Texas, Germany",
        "Boston, Bavaria",
        "Kenya, Uganda",
        # Two countries that share the name "Congo".
        "Congo, DR Congo",
    ],
)
def test_an_area_without_the_place_gives_no_match(places: Resolver, text: str) -> None:
    assert places.resolve(text).entity_id is None


def test_a_village_does_not_come_before_a_city_of_its_name(places: Resolver) -> None:
    assert places.resolve("Boston").entity_id == "boston"


def test_a_misspelt_place_is_corrected_inside_its_area(places: Resolver) -> None:
    result = places.resolve("Muncih, Bavaria")
    assert result.entity_id == "munich"
    assert result.is_spelling_correction


def test_a_stored_name_with_its_area_may_lack_its_accents(places: Resolver) -> None:
    assert places.resolve("Bayamón, Texas").entity_id == "bayamón"
    # Without the accent the town inside it has the name too, and a town comes first.
    assert places.resolve("Bayamon, Texas").entity_id == "bayamón-town"


def test_the_context_of_the_call_still_counts(places: Resolver) -> None:
    def found(text: str, **context: object) -> str | None:
        return places.resolve(text, context=context).entity_id

    assert found("Munich, Bavaria", country="DE") == "munich"
    assert found("Munich, Bavaria", country="US") is None
    assert found("Munich, Bavaria", parent_ids=["country/DEU"]) == "munich"
    for text in ("Munich, Bavaria", "Muncih, Bavaria"):
        assert found(text, parent_ids=["texas"]) is None
    assert found("Munich, Bavaria", entity_types=["geo.admin1"]) is None


def test_an_organization_with_its_country_is_no_place(places: Resolver) -> None:
    name = "World Bank, United States"
    alone = places.resolve(name, domain="org")
    assert places.resolve(name).entity_id == alone.entity_id


def test_a_list_of_a_country_and_its_area_keeps_its_answer(places: Resolver) -> None:
    assert places.resolve("China, Hong Kong SAR").entity_id == "country/HKG"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Arabia, Saudi", "country/SAU"),
        ("Lucia, St.", "country/LCA"),
        ("Burkina, Faso", "country/BFA"),
        ("Antigua, Barbuda", "country/ATG"),
    ],
)
def test_the_words_of_a_country_in_another_order_are_its_name(
    places: Resolver, text: str, expected: str
) -> None:
    assert places.resolve(text).entity_id == expected


def test_an_own_record_needs_no_link_to_its_area() -> None:
    depot = {"name": "Acme Depot North, France", "entity_type": "geo.city"}
    with (
        Resolver.from_modules(module_ids=["geo.countries"]) as countries,
        countries.augment([depot], link_on=["name"], on_miss="mint") as own,
    ):
        assert own.resolve("Acme Depot Nrth, France").is_resolved


def test_no_match_keeps_the_closest_names(places: Resolver) -> None:
    result = places.resolve("World Bank, Kenya")
    assert result.entity_id is None
    assert result.candidates


def test_a_region_or_continent_is_an_area_too():
    with Resolver.auto(warm=False) as resolver:
        assert resolver.resolve_id("Kenya, Eastern Africa") == "country/KEN"
        assert resolver.resolve_id("Zambia (Africa)") == "country/ZMB"
        assert resolver.resolve_id("Kenya, South America") is None
