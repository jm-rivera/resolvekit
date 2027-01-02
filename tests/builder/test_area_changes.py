"""Tests for the corrections to the areas of the optional packs."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from resolvekit._core.linking.retired import RetiredId
from resolvekit.builder.sqlite import SCHEMA_SQL
from scripts.data_maintenance import area_changes


def _database(path: Path, links: dict[str, list[str]]) -> Path:
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA_SQL)
        for key, parents in links.items():
            db.execute(
                "INSERT INTO entities VALUES (?, 'geo.admin1', ?, ?, NULL, NULL, '{}')",
                (key, key, key),
            )
            db.execute(
                "INSERT INTO names VALUES (?, 'canonical', ?, ?, 'en', '', 1)",
                (key, key, key),
            )
            db.executemany(
                "INSERT INTO relations VALUES (?, 'contained_in', ?, NULL, NULL)",
                [(key, parent) for parent in parents],
            )
    return path


def _rows(path: Path, query: str) -> set[tuple[str, ...]]:
    with closing(sqlite3.connect(path)) as db:
        return set(db.execute(query))


def test_an_area_takes_the_names_codes_and_places_of_its_double(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = {"double": RetiredId("county", {}, "geo.admin1")}
    monkeypatch.setattr(area_changes, "retired_ids", lambda: table)
    links = {
        "county": ["double", "kenya"],
        "double": ["kenya", "east"],
        "town": ["double"],
    }
    database = _database(tmp_path / "area.sqlite", links)
    with closing(sqlite3.connect(database)) as db, db:
        db.executemany(
            "INSERT INTO codes VALUES (?, ?, ?, ?)",
            [
                ("county", "wikidata", "Q1", "q1"),
                ("double", "wikidata", "Q2", "q2"),
                ("double", "iso3166_2", "KE-03", "ke-03"),
            ],
        )

    area_changes.merge_retired([database])

    assert _rows(database, "SELECT entity_id, name_kind, value FROM names") == {
        ("county", "canonical", "county"),
        ("county", "alias", "double"),
        ("town", "canonical", "town"),
    }
    assert _rows(database, "SELECT entity_id, value FROM codes") == {
        ("county", "Q1"),
        ("county", "KE-03"),
    }
    assert _rows(database, "SELECT entity_id, target_id FROM relations") == {
        ("county", "kenya"),
        ("county", "east"),
        ("town", "county"),
    }


def test_a_listed_code_belongs_to_one_place_in_all_packs(tmp_path: Path) -> None:
    regions = _database(tmp_path / "region.sqlite", {"callao": []})
    provinces = _database(tmp_path / "province.sqlite", {"province": []})
    for path, place, code in (
        (regions, "callao", "PE-OLD"),
        (provinces, "province", "PE-CAL"),
    ):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "INSERT INTO codes VALUES (?, 'iso3166_2', ?, ?)",
                (place, code, code.casefold()),
            )

    area_changes.correct_area_codes([regions, provinces], {"callao": "PE-CAL"})

    codes = "SELECT entity_id, value FROM codes"
    assert _rows(regions, codes) == {("callao", "PE-CAL")}
    assert _rows(provinces, codes) == set()


def test_links_are_changed_in_every_pack_that_has_the_place(tmp_path: Path) -> None:
    areas = _database(
        tmp_path / "area.sqlite", {"volta": [], "oti": [], "jasikan": ["volta"]}
    )
    cities = _database(tmp_path / "city.sqlite", {"jasikan": ["volta"]})
    drop = {"entity_id": "jasikan", "change": "drop", "parent": "volta"}
    add = {"entity_id": "jasikan", "change": "add", "parent": "oti"}

    area_changes.change_links([areas, cities], [drop, add])

    for database in (areas, cities):
        assert _rows(database, "SELECT entity_id, target_id FROM relations") == {
            ("jasikan", "oti")
        }
    with pytest.raises(ValueError, match="No link"):
        area_changes.change_links([areas, cities], [drop])
    with pytest.raises(ValueError, match="unknown"):
        area_changes.change_links([areas, cities], [{**add, "parent": "absent"}])


def test_a_place_gets_the_code_of_its_nearest_country(tmp_path: Path) -> None:
    countries = _database(
        tmp_path / "country.sqlite",
        {"france": [], "caledonia": ["france"], "spain": [], "union": []},
    )
    with closing(sqlite3.connect(countries)) as db, db:
        db.executemany(
            "INSERT INTO codes VALUES (?, 'iso2', ?, ?)",
            [
                ("france", "FR", "fr"),
                ("caledonia", "NC", "nc"),
                ("spain", "ES", "es"),
                ("union", "SU", "su"),
            ],
        )
        db.execute(
            "UPDATE entities SET valid_until = '1991-12-26' WHERE entity_id = 'union'"
        )
    places = _database(
        tmp_path / "place.sqlite",
        {
            "south": ["caledonia"],
            "town": ["south"],
            "port": ["france", "caledonia"],
            "border": ["france", "spain"],
            "disputed": ["claimed"],
            "claimed": ["france", "spain"],
            "former": ["union"],
        },
    )

    with closing(sqlite3.connect(places)) as db, db:
        db.execute(
            "INSERT INTO codes VALUES ('claimed', 'iso3166_2', 'ES-ML', 'es-ml')"
        )

    area_changes.store_countries([places], countries)

    assert _rows(
        places, "SELECT entity_id, attrs_json ->> '$.country_code' FROM entities"
    ) == {
        ("south", "NC"),
        ("town", "NC"),
        ("port", "NC"),
        ("border", None),
        ("disputed", "ES"),
        ("claimed", "ES"),
        ("former", None),
    }
