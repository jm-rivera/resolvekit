"""Regression cases for the December label repair."""

import csv
import gzip
import sqlite3
from collections import Counter
from contextlib import closing

import pytest

from scripts.data_maintenance.repair_candidate import SNAPSHOTS, repair_labels


def test_reconciliation_inventory() -> None:
    with gzip.open(
        SNAPSHOTS / "admin-names-2026-12.csv.gz", "rt", encoding="utf-8"
    ) as f:
        rows = list(csv.DictReader(f))
    assert len({r["entity_id"] for r in rows}) == len(rows)
    assert Counter(r["level"] for r in rows) == {
        "2": 3965,
        "3": 19914,
        "4": 22806,
        "5": 1223,
    }
    assert all(
        r["source"] and r["reference"] and r["lang"] and r["name"] != r["entity_id"]
        for r in rows
    )
    assert not any(r["name"].startswith("?") for r in rows)
    assert not any("lat " in r["name"] and "long " in r["name"] for r in rows)
    names = {r["entity_id"]: r["name"] for r in rows}
    assert names["wikidataId/Q14293332"] == "Car Township"
    assert names["wikidataId/Q27338998"] == "Bongmyeong 1(il) Dong"


def fixture_db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE entities(entity_id,entity_type,canonical_name,canonical_name_norm);
        CREATE TABLE names(entity_id,name_kind,value,value_norm,lang);
        CREATE TABLE relations(entity_id,relation_type,target_id);
        INSERT INTO entities VALUES ('x','geo.admin3','x','x');
        INSERT INTO names VALUES ('x','canonical','x','x','en'), ('x','alias','Other','other','en');
        INSERT INTO relations VALUES ('x','contained_in','parent');
    """)
    return db


ROW = {
    "entity_id": "x",
    "name": "Málaga",
    "lang": "es",
    "source": "WD local",
    "parents": "parent",
    "level": "3",
}


def test_label_repair_preserves_aliases_and_language() -> None:
    with closing(fixture_db()) as db, db:
        repair_labels(db, [ROW])
        assert db.execute("SELECT canonical_name FROM entities").fetchone() == (
            "Málaga",
        )
        assert db.execute(
            "SELECT value,lang FROM names ORDER BY name_kind"
        ).fetchall() == [("Other", "en"), ("Málaga", "es")]
        with pytest.raises(ValueError, match="placeholder"):
            repair_labels(db, [ROW])


@pytest.mark.parametrize(
    "change",
    [
        {"level": "2"},
        {"parents": "other"},
        {"name": "x"},
        {"lang": ""},
        {"name": "? unknown"},
    ],
)
def test_unsafe_repair_rolls_back(change: dict[str, str]) -> None:
    with closing(fixture_db()) as db:
        with pytest.raises(ValueError), db:
            repair_labels(db, [{**ROW, **change}])
        assert db.execute("SELECT canonical_name FROM entities").fetchone() == ("x",)


def test_missing_canonical_rolls_back() -> None:
    with closing(fixture_db()) as db:
        db.execute("DELETE FROM names WHERE name_kind='canonical'")
        db.commit()
        with pytest.raises(ValueError, match="single canonical"), db:
            repair_labels(db, [ROW])
        assert db.execute("SELECT canonical_name FROM entities").fetchone() == ("x",)
