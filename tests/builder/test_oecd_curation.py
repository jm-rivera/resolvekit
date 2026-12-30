"""Curated OECD facts."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
import yaml

from resolvekit.builder import oecd_curation
from resolvekit.builder.oecd_curation import (
    build_oecd_curation_contribution,
    rows_for,
)
from resolvekit.builder.pipeline.contribution import apply_contribution
from tests.builder.test_oecd_dac import _SCHEMA


def _database(path: Path, records: dict[str, tuple[str, list[str], dict[str, str]]]):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(_SCHEMA)
        for entity_id, (entity_type, names, codes) in records.items():
            db.execute(
                "INSERT INTO entities VALUES(?,?,?,?,NULL,NULL,'{}')",
                (entity_id, entity_type, names[0], names[0].casefold()),
            )
            db.executemany(
                "INSERT INTO names VALUES(?,'alias',?,?,'en','',0)",
                [(entity_id, name, name.casefold()) for name in names],
            )
            db.executemany(
                "INSERT INTO codes VALUES(?,?,?,?)",
                [(entity_id, s, v, v.lower()) for s, v in codes.items()],
            )
    return path


@pytest.fixture
def org_db(tmp_path: Path) -> Path:
    agency = "org.government_organization"
    return _database(
        tmp_path / "org.sqlite",
        {
            "org/oecd:agency:USA:22": (agency, ["OPIC"], {}),
            "org/oecd:agency:DNK:3": (agency, ["Impact Fund Denmark"], {}),
            "org/oecd:agency:JPN:8": (agency, ["Japanese Co-operation Agency"], {}),
            "org/oecd:agency:1016:2": (agency, ["Private Sector Facility", "GCF"], {}),
            "org/oecd:agency:1022:10": (agency, ["IOM"], {}),
            "org/oecd:agency:CHE:5": (agency, ["Economic Affairs", "Seco"], {}),
        },
    )


def test_rows_for_an_org_build(org_db: Path) -> None:
    contribution = build_oecd_curation_contribution([org_db])

    assert [(n["entity_id"], n["value"]) for n in contribution.names] == [
        ("org/oecd:agency:1022:10", "International Organisation for Migration"),
        ("org/oecd:agency:1022:10", "International Organization for Migration"),
        ("org/oecd:agency:DNK:3", "IFDK"),
        ("org/oecd:agency:DNK:3", "IFU"),
        ("org/oecd:agency:DNK:3", "Investment Fund for Developing Countries"),
        ("org/oecd:agency:CHE:5", "SECO"),
    ]
    assert contribution.names_to_delete == [
        {"entity_id": "org/oecd:agency:1016:2", "value_norm": "gcf"}
    ]
    edges = {
        (r["entity_id"], r["relation_type"], r["target_id"])
        for r in contribution.relations
    }
    assert edges == {
        ("org/oecd:agency:USA:22", "succeeded_by", "org/oecd:agency:USA:34"),
    }
    assert contribution.relations_to_delete == [
        {
            "entity_id": "org/oecd:agency:1022:10",
            "relation_type": "subsidiary_of",
            "target_id": "org/oecd:provider:1022",
        }
    ]
    assert contribution.entity_validity_updates == [
        {
            "entity_id": "org/oecd:agency:USA:22",
            "valid_from": None,
            "valid_until": "2019-12-20",
        }
    ]


def test_second_run_adds_nothing(org_db: Path) -> None:
    def content() -> list[list[tuple[object, ...]]]:
        with closing(sqlite3.connect(org_db)) as db:
            return [
                sorted(db.execute(f"SELECT * FROM {table}"), key=repr)
                for table in ("entities", "names", "codes", "relations")
            ]

    runs = []
    for _ in range(2):
        rows = rows_for(build_oecd_curation_contribution([org_db]), org_db)
        with closing(sqlite3.connect(org_db)) as db, db:
            apply_contribution(conn=db, contribution=rows)
        runs.append(content())
    assert runs[0] == runs[1]
    types = {row[0]: row[1] for row in runs[0][0]}
    assert types["org/oecd:agency:1022:10"] == "org.institution"
    names = {row[0]: row[2] for row in runs[0][0]}
    assert names["org/oecd:agency:JPN:8"] == "Japan International Cooperation Agency"
    # The curated name replaces the capitals of the list.
    stored = {row[2] for row in runs[0][1] if row[0] == "org/oecd:agency:CHE:5"}
    assert stored == {"Economic Affairs", "SECO"}


def test_rows_for_keeps_each_database_to_its_own_entities(
    org_db: Path, tmp_path: Path
) -> None:
    geo_db = _database(
        tmp_path / "geo.sqlite",
        {"geo.region/oecd:498": ("geo.region", ["America, regional"], {})},
    )
    contribution = build_oecd_curation_contribution([geo_db, org_db])
    geo_rows = rows_for(contribution, geo_db)
    assert [n["value"] for n in geo_rows.names] == [
        "Latin America & Caribbean Regional"
    ]
    assert geo_rows.codes == []
    org_rows = rows_for(contribution, org_db)
    assert {n["entity_id"] for n in org_rows.names} == {
        "org/oecd:agency:DNK:3",
        "org/oecd:agency:1022:10",
        "org/oecd:agency:CHE:5",
    }
    assert len(org_rows.names_to_delete) == 1
    assert geo_rows.names_to_delete == []


def test_curation_file_names_every_known_section() -> None:
    curation = yaml.safe_load(oecd_curation._CURATION_YAML.read_text(encoding="utf-8"))
    assert set(curation) == {
        "version",
        "agencies",
        "recipients",
        "recipient_continents",
        "channels",
    }
