"""One record for each organization."""

import sqlite3
from contextlib import closing
from pathlib import Path

from resolvekit.builder.institutions import build_institution_contributions
from scripts.build.build_organizations import DATA_ROOT, rebuild
from tests.builder.test_oecd_curation import _database

UNICEF = "org/oecd:provider:963"
OLD = "UN_Children_Fund"
ESCAP = "undata-geo/G00600010"


def _pairs(rows: list[dict[str, object]], *keys: str) -> set[tuple[object, ...]]:
    return {tuple(row[key] for key in keys) for row in rows}


def test_a_replacement_takes_the_rows_of_the_retired_record(tmp_path: Path) -> None:
    org = _database(
        tmp_path / "org.sqlite",
        {
            UNICEF: ("org.institution", ["UNICEF"], {"oecd:provider": "963"}),
            OLD: (
                "org.institution",
                ["United Nations Children's Fund (UNICEF)", "UN_Children Fund"],
                {"dcid": OLD, "oecd:provider": "0"},
            ),
            "child": ("org.institution", ["Child"], {}),
        },
    )
    geo = _database(
        tmp_path / "geo.sqlite", {ESCAP: ("geo.region", ["ESCAP"], {"undata": "g1"})}
    )
    with closing(sqlite3.connect(org)) as db, db:
        db.execute(
            "INSERT INTO relations VALUES('child','subsidiary_of',?,NULL,'2020-01-01')",
            (OLD,),
        )

    found = build_institution_contributions({"geo": geo, "org": org})

    rows = found["org"]
    assert _pairs(rows.names, "entity_id", "value") == {
        (UNICEF, "United Nations Children's Fund (UNICEF)"),
        (UNICEF, "United Nations Children's Fund"),
        (ESCAP, "ESCAP"),
    }
    # The replacement keeps its own provider code.
    assert _pairs(rows.codes, "entity_id", "system", "value") == {
        (UNICEF, "dcid", OLD),
        (ESCAP, "undata", "g1"),
    }
    assert _pairs(rows.relations, "entity_id", "target_id", "valid_until") == {
        ("child", UNICEF, "2020-01-01")
    }
    # An institution that UN statistics list as a region moves to the org database.
    assert _pairs(rows.entities, "entity_id", "entity_type") == {
        (ESCAP, "org.institution")
    }


def test_the_packs_match_the_curated_lists(tmp_path: Path) -> None:
    assert rebuild(DATA_ROOT, output=tmp_path) == []
