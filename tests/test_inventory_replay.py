"""Release inventory checks independent of remote data downloads."""

import gzip
import json
from collections import Counter

import pytest

from scripts.data_maintenance.reconcile_inventory import SNAPSHOT, apply, validate_plan


def test_replay_rejects_unverified_database(tmp_path):
    snapshot = tmp_path / "test.gz"
    with gzip.open(snapshot, "wt") as handle:
        json.dump({"modules": {"geo.admin4": []}, "base": {}}, handle)
    with pytest.raises(ValueError, match="baseline"):
        apply(tmp_path, snapshot)


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "wikidataId/Q1"},
        {"id": "wikidataId/Qbad/extra"},
        {"parent": "missing"},
        {"name": "wikidataId/Q2"},
        {"lang": " "},
        {"entity_type": "org.lending_entity"},
        {"reference": ""},
    ],
)
def test_bad_admin_addition(bad):
    row = {
        "op": "add",
        "id": "wikidataId/Q2",
        "parent": "wikidataId/Q1",
        "name": "Locality",
        "lang": "en",
        "source": "register",
        "reference": "ref",
    }
    owners = {"wikidataId/Q1": "geo.admin3"}
    validate_plan({"geo.admin4": [row]}, owners)
    with pytest.raises(ValueError):
        validate_plan({"geo.admin4": [row | bad]}, owners)


def test_inventory_coverage():
    with gzip.open(SNAPSHOT, "rt", encoding="utf-8") as handle:
        plan = json.load(handle)
    assert len(plan["base"]) == 16
    assert plan["modules"].keys() <= plan["base"].keys()
    rows = [r for group in plan["modules"].values() for r in group]
    counts = Counter(r["op"] for r in rows)
    assert counts["label"] == 16957
    assert counts["add"] == 5158
    assert counts["ancestor"] == 2190
    assert counts["drop_self"] == 4
    assert {
        (r["parent"], *r["retained"]) for r in rows if r["op"] == "drop_parent"
    } == {("country/FRA", "country/NCL")}
    assert counts["drop_parent"] == 3
    added = [r for r in rows if r["op"] == "add_parent"]
    outermost = {f"country/{code}" for code in ("GLP", "GUF", "MAF", "MTQ", "REU")}
    in_union = [r for r in added if r["parent"] == "EuropeanUnion"]
    assert len(in_union) == 63
    assert all(outermost & set(r["parents"]) for r in in_union)
    assert {
        (r["id"], r["parent"], *r["parents"]) for r in added if r not in in_union
    } == {
        (f"nuts/{code}", "country/FRA", "country/FXX")
        for code in ("FR24", "FR51", "FR82", "FR83")
    }
    assert counts["org"] == 6
    assert counts["coordinates"] == 4431
    assert len({r["id"] for r in rows if r["op"] in {"add", "org"}}) == 5164


def test_register_parent_code_matches_planned_parent_id():
    parent = {
        "op": "add",
        "id": "wikidataId/Q2",
        "parent": "wikidataId/Q1",
        "name": "Unit",
        "lang": "en",
        "source": "elstat_2026",
        "reference": "230301",
        "codes": {"elstat": "230301"},
        "attrs": {"elstat_parent": "2303"},
    }
    child = parent | {
        "id": "wikidataId/Q3",
        "parent": parent["id"],
        "name": "Settlement",
        "reference": "24040101",
        "codes": {"elstat": "24040101"},
        "attrs": {"elstat_parent": "240401"},
    }
    with pytest.raises(ValueError, match="ELSTAT hierarchy"):
        validate_plan(
            {"geo.admin5": [child], "geo.admin4": [parent]},
            {"wikidataId/Q1": "geo.admin2"},
        )


def test_higher_ancestor_requires_a_valid_path_and_country():
    owners = {"child": "geo.admin4", "area": "geo.admin1", "country": "geo.countries"}
    row = {
        "op": "ancestor",
        "source": "datacommons",
        "reference": "record",
        "id": "child",
        "country": "country",
        "parent": "area",
        "path": ["child", "intermediate", "area"],
    }
    validate_plan({"geo.admin4": [row]}, owners)
    for bad in [
        {"path": ["child", "area", "area"]},
        {"path": ["other", "area"]},
        {"path": ["child", "missing"], "parent": "missing"},
        {"country": "area"},
        {"path": ["child"], "parent": "child"},
    ]:
        with pytest.raises(ValueError, match="Invalid ancestor"):
            validate_plan({"geo.admin4": [row | bad]}, owners)


@pytest.mark.parametrize(
    ("operation", "dropped"),
    [({"op": "drop_self"}, "child"), ({"op": "drop_parent", "parent": "far"}, "far")],
)
def test_dropped_link_preserves_other_edges(operation, dropped):
    import sqlite3
    from contextlib import closing

    from resolvekit._core.util.normalization import TextNormalizer
    from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE
    from scripts.data_maintenance.reconcile_inventory import change

    norm = TextNormalizer(GEO_NORMALIZATION_PROFILE)
    row = {
        **operation,
        "id": "child",
        "retained": ["area"],
        "source": "register",
        "reference": "ref",
    }
    owners = dict.fromkeys(["child", "area", "far"], "geo.admin2")
    validate_plan({"geo.admin2": [row]}, owners)
    with pytest.raises(ValueError, match="Missing retained parent"):
        validate_plan({"geo.admin2": [row | {"retained": [dropped]}]}, owners)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE TABLE relations(entity_id, relation_type, target_id, valid_from, valid_until)"
        )
        db.executemany(
            "INSERT INTO relations VALUES('child','contained_in',?,NULL,NULL)",
            [("area",), (dropped,)],
        )
        db.commit()
        with pytest.raises(ValueError, match="Unexpected parents to drop"), db:
            change(db, "geo.admin2", row | {"retained": ["wrong"]}, norm)
        with db:
            change(db, "geo.admin2", row, norm)
        assert db.execute("SELECT target_id FROM relations").fetchall() == [("area",)]


def test_additional_parent_requires_the_reviewed_parents():
    import sqlite3
    from contextlib import closing

    from resolvekit._core.util.normalization import TextNormalizer
    from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE
    from scripts.data_maintenance.reconcile_inventory import change

    owners = {
        "area": "geo.admin1",
        "part": "geo.countries",
        "country": "geo.countries",
        "region": "geo.regions",
        "union": "geo.continental_unions",
        "town": "geo.cities",
    }
    row = {
        "op": "add_parent",
        "id": "area",
        "parents": ["part"],
        "parent": "country",
        "source": "register",
        "reference": "ref",
    }
    validate_plan({"geo.admin1": [row]}, owners)
    validate_plan({"geo.cities": [row | {"id": "town", "parent": "union"}]}, owners)
    for bad in [{"parents": []}, {"parent": "part"}, {"parent": "region"}]:
        with pytest.raises(ValueError, match="Invalid additional parent"):
            validate_plan({"geo.admin1": [row | bad]}, owners)

    norm = TextNormalizer(GEO_NORMALIZATION_PROFILE)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE TABLE relations(entity_id, relation_type, target_id, valid_from, valid_until)"
        )
        db.execute(
            "INSERT INTO relations VALUES('area','contained_in','part',NULL,NULL)"
        )
        with pytest.raises(ValueError, match="Unexpected parents"):
            change(db, "geo.admin1", row | {"parents": ["other"]}, norm)
        change(db, "geo.admin1", row, norm)
        assert db.execute("SELECT target_id FROM relations").fetchall() == [
            ("part",),
            ("country",),
        ]
        with pytest.raises(ValueError, match="Unexpected parents"):
            change(db, "geo.admin1", row, norm)


@pytest.mark.parametrize(
    "row",
    [
        {"op": "coordinates", "lat": float("nan"), "lon": 0.0},
        {
            "op": "org",
            "name": "Office",
            "lang": "en",
            "source": "register",
            "reference": "ref",
            "attrs": {"budget": float("nan")},
        },
    ],
    ids=["update", "insert"],
)
def test_replay_refuses_to_write_nan_attributes(row):
    import sqlite3
    from contextlib import closing

    from resolvekit._core.util.normalization import TextNormalizer
    from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE
    from scripts.data_maintenance.reconcile_inventory import change

    norm = TextNormalizer(GEO_NORMALIZATION_PROFILE)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE entities(entity_id, a, b, c, d, e, attrs_json)")
        db.execute("INSERT INTO entities(entity_id, attrs_json) VALUES('old', '{}')")
        key = "old" if row["op"] == "coordinates" else "new"
        with pytest.raises(ValueError, match="JSON compliant"):
            change(db, "org.institutions", row | {"id": key}, norm)


def test_replay_schema_matches_the_published_search_index(tmp_path):
    import sqlite3
    from contextlib import closing

    from resolvekit.builder.sqlite import copy_subset_to_datapack
    from scripts.data_maintenance.replay_remote import DATA, PUBLISHED_SCHEMA

    source = DATA / "geo" / "continents" / "entities.sqlite"
    rebuilt = tmp_path / "entities.sqlite"
    copy_subset_to_datapack(source, rebuilt, set(), schema_sql=PUBLISHED_SCHEMA)
    with closing(sqlite3.connect(rebuilt)) as db:
        (layout,) = db.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'names_fts'"
        ).fetchone()
    # The text in the packs of data-v2026.12
    assert layout == (
        "CREATE VIRTUAL TABLE names_fts USING fts5(\n"
        "        entity_id,\n"
        "        value_norm,\n"
        "        content='names',\n"
        "        content_rowid='rowid',\n"
        "        tokenize='unicode61 remove_diacritics 1'\n"
        "    )"
    )


def test_replay_checks_country_ids_and_allows_other_changes(tmp_path):
    import shutil
    import sqlite3
    from contextlib import closing

    from resolvekit.builder.utils import sha256_file
    from scripts.data_maintenance.replay_remote import DATA, verified_hash

    database = tmp_path / "entities.sqlite"
    shutil.copyfile(DATA / "geo" / "countries" / "entities.sqlite", database)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DELETE FROM relations WHERE entity_id = 'country/XKS'")
    assert verified_hash(database, "geo.countries") == sha256_file(database)

    for statement in (
        "UPDATE entities SET entity_id = 'country/XKX' WHERE entity_id = 'country/XKS'",
        "DELETE FROM entities WHERE entity_id = 'country/XKX'",
    ):
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(statement)
        with pytest.raises(ValueError, match=r"geo\.countries differ"):
            verified_hash(database, "geo.countries")


def test_replay_stops_before_downloads_when_country_ids_differ(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    from scripts.data_maintenance import replay_remote

    folder = tmp_path / "data" / "geo" / "countries"
    folder.mkdir(parents=True)
    with closing(sqlite3.connect(folder / "entities.sqlite")) as db, db:
        db.execute("CREATE TABLE entities(entity_id)")
        db.execute("INSERT INTO entities VALUES('country/FRA')")
    monkeypatch.setattr(replay_remote, "DATA", tmp_path / "data")
    with pytest.raises(ValueError, match=r"geo\.countries differ"):
        replay_remote.replay(tmp_path / "cache", inputs=tmp_path)
    assert not (tmp_path / "cache").exists()
