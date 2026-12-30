"""Tests for GraphContribution and apply_contribution."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from resolvekit.builder.pipeline.contribution import (
    GraphContribution,
    apply_contribution,
    name_row,
)
from resolvekit.builder.sqlite.context import connect_sqlite, transaction

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    entity_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    canonical_name_norm TEXT NOT NULL,
    valid_from TEXT,
    valid_until TEXT,
    attrs_json TEXT
);
CREATE TABLE IF NOT EXISTS names (
    entity_id TEXT NOT NULL,
    name_kind TEXT NOT NULL,
    value TEXT NOT NULL,
    value_norm TEXT NOT NULL,
    lang TEXT NOT NULL DEFAULT '',
    script TEXT NOT NULL DEFAULT '',
    is_preferred INTEGER DEFAULT 0,
    PRIMARY KEY (entity_id, name_kind, value_norm, lang, script)
);
CREATE TABLE IF NOT EXISTS codes (
    entity_id TEXT NOT NULL,
    system TEXT NOT NULL,
    value TEXT NOT NULL,
    value_norm TEXT NOT NULL,
    PRIMARY KEY (entity_id, system)
);
CREATE TABLE IF NOT EXISTS relations (
    entity_id TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    valid_from TEXT,
    valid_until TEXT,
    PRIMARY KEY (entity_id, relation_type, target_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS names_fts USING fts5(entity_id, value_norm);
"""


def _make_db(tmp_path: Path) -> Path:
    db = tmp_path / "test.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(_SCHEMA)
    conn.commit()
    conn.close()
    return db


def _seed_entity(db: Path, entity_id: str, canonical_name: str) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT OR IGNORE INTO entities VALUES (?, 'geo.country', ?, ?, NULL, NULL, '{}')",
        (entity_id, canonical_name, canonical_name.lower()),
    )
    conn.commit()
    conn.close()


def _query_one(db: Path, sql: str, params: tuple = ()) -> tuple | None:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


def _run(db: Path, contrib: GraphContribution) -> dict[str, int]:
    with connect_sqlite(db, busy_timeout_ms=30000) as conn, transaction(conn):
        return apply_contribution(conn=conn, contribution=contrib)


@pytest.mark.unit
def test_apply_contribution_inserts_all_tables(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _seed_entity(db, "country/DEU", "Germany")

    contrib = GraphContribution(
        entities=[
            {
                "entity_id": "country/X",
                "entity_type": "geo.country",
                "canonical_name": "X",
                "canonical_name_norm": "x",
                "valid_from": None,
                "valid_until": None,
                "attrs_json": "{}",
            }
        ],
        names=[
            {
                "entity_id": "country/X",
                "name_kind": "alias",
                "value": "Ex",
                "value_norm": "ex",
                "lang": "en",
                "script": "",
                "is_preferred": 0,
            }
        ],
        codes=[
            {
                "entity_id": "country/X",
                "system": "iso3",
                "value": "XXX",
                "value_norm": "xxx",
            }
        ],
        relations=[
            {
                "entity_id": "country/X",
                "relation_type": "part_of",
                "target_id": "country/DEU",
                "valid_from": None,
                "valid_until": None,
            }
        ],
    )

    deltas = _run(db, contrib)
    assert deltas == {"entities": 1, "names": 1, "codes": 1, "relations": 1}


@pytest.mark.unit
def test_apply_contribution_uses_or_ignore_not_replace(tmp_path: Path) -> None:
    """A second canonical_name for an existing entity_id does not overwrite it."""
    db = _make_db(tmp_path)
    _seed_entity(db, "country/X", "Original")

    contrib = GraphContribution(
        entities=[
            {
                "entity_id": "country/X",
                "entity_type": "geo.country",
                "canonical_name": "OVERWRITTEN",
                "canonical_name_norm": "overwritten",
                "valid_from": None,
                "valid_until": None,
                "attrs_json": "{}",
            }
        ]
    )

    _run(db, contrib)

    row = _query_one(
        db, "SELECT canonical_name FROM entities WHERE entity_id='country/X'"
    )
    assert row is not None
    assert row[0] == "Original", (
        f"canonical_name must not be overwritten by apply_contribution; got: {row[0]!r}"
    )


@pytest.mark.unit
def test_apply_contribution_removal_cascades(tmp_path: Path) -> None:
    """entity_ids_to_delete cascades to names, codes and relations in both directions."""
    db = _make_db(tmp_path)
    _seed_entity(db, "country/X", "X")
    _seed_entity(db, "country/Y", "Y")
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT OR IGNORE INTO names VALUES ('country/X','alias','Xalias','xalias','en','',0)"
    )
    conn.execute("INSERT OR IGNORE INTO codes VALUES ('country/X','iso3','XXX','xxx')")
    conn.execute(
        "INSERT OR IGNORE INTO relations VALUES ('country/X','part_of','country/Y',NULL,NULL)"
    )
    conn.execute(
        "INSERT OR IGNORE INTO relations VALUES ('country/Y','part_of','country/X',NULL,NULL)"
    )
    conn.commit()
    conn.close()

    contrib = GraphContribution(entity_ids_to_delete=["country/X"])
    deltas = _run(db, contrib)

    assert _query_one(db, "SELECT 1 FROM entities WHERE entity_id='country/X'") is None
    assert _query_one(db, "SELECT 1 FROM names WHERE entity_id='country/X'") is None
    assert _query_one(db, "SELECT 1 FROM codes WHERE entity_id='country/X'") is None
    assert _query_one(db, "SELECT 1 FROM relations WHERE entity_id='country/X'") is None
    assert _query_one(db, "SELECT 1 FROM relations WHERE target_id='country/X'") is None
    assert (
        _query_one(db, "SELECT 1 FROM entities WHERE entity_id='country/Y'") is not None
    )
    assert deltas["names"] == -1
    assert deltas["entities"] == -1


@pytest.mark.unit
def test_apply_contribution_names_to_delete_removes_only_named_alias(
    tmp_path: Path,
) -> None:
    db = _make_db(tmp_path)
    _seed_entity(db, "EuropeanUnion", "European Union")
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT OR IGNORE INTO names VALUES "
        "('EuropeanUnion','alias','EU Institutions','eu institutions','en','',0)"
    )
    conn.execute(
        "INSERT OR IGNORE INTO names VALUES "
        "('EuropeanUnion','canonical','European Union','european union','en','',1)"
    )
    conn.commit()
    conn.close()

    contrib = GraphContribution(
        names_to_delete=[
            {"entity_id": "EuropeanUnion", "value_norm": "eu institutions"}
        ]
    )
    deltas = _run(db, contrib)

    assert (
        _query_one(db, "SELECT 1 FROM names WHERE value_norm='eu institutions'") is None
    )
    assert (
        _query_one(db, "SELECT 1 FROM names WHERE value_norm='european union'")
        is not None
    )
    assert (
        _query_one(db, "SELECT 1 FROM entities WHERE entity_id='EuropeanUnion'")
        is not None
    )
    assert deltas["names"] == -1


@pytest.mark.unit
def test_apply_contribution_names_to_delete_runs_after_inserts(tmp_path: Path) -> None:
    """A delete wins over an insert of the same (entity_id, value_norm) in one apply."""
    db = _make_db(tmp_path)
    _seed_entity(db, "EuropeanUnion", "European Union")

    contrib = GraphContribution(
        names=[
            {
                "entity_id": "EuropeanUnion",
                "name_kind": "alias",
                "value": "EU Institutions",
                "value_norm": "eu institutions",
                "lang": "en",
            }
        ],
        names_to_delete=[
            {"entity_id": "EuropeanUnion", "value_norm": "eu institutions"}
        ],
    )
    _run(db, contrib)

    assert (
        _query_one(db, "SELECT 1 FROM names WHERE value_norm='eu institutions'") is None
    )


@pytest.mark.unit
def test_apply_contribution_deletes_relations_before_inserting(
    tmp_path: Path,
) -> None:
    """A deleted link stays gone unless re-emitted, and other links stay."""
    db = _make_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO relations VALUES (?, ?, ?, ?, ?)",
        [
            # Deleted.
            ("country/DEU", "member_of", "groups/WB", None, None),
            # Re-emitted with the same dates, and not deleted.
            ("country/FRA", "member_of", "groups/WB", "1960-01-01", "1970-01-01"),
            # Deleted and re-emitted with another date.
            ("country/GBR", "member_of", "groups/WB", "2000-01-01", None),
            # Different relation type, same target.
            ("country/DEU", "part_of", "groups/WB", None, None),
            # Same relation type, different target.
            ("country/DEU", "member_of", "groups/OTHER", None, None),
        ],
    )
    conn.commit()
    conn.close()

    contribution = GraphContribution(
        relations=[
            {
                "entity_id": "country/FRA",
                "relation_type": "member_of",
                "target_id": "groups/WB",
                "valid_from": "1960-01-01",
                "valid_until": "1970-01-01",
            },
            {
                "entity_id": "country/GBR",
                "relation_type": "member_of",
                "target_id": "groups/WB",
                "valid_from": "2001-01-01",
                "valid_until": None,
            },
        ],
        relations_to_delete=[
            {
                "entity_id": country,
                "relation_type": "member_of",
                "target_id": "groups/WB",
            }
            for country in ("country/DEU", "country/GBR")
        ],
    )

    first = _run(db, contribution)
    assert first == {"entities": 0, "names": 0, "codes": 0, "relations": -1}
    assert (
        _query_one(
            db,
            "SELECT 1 FROM relations WHERE entity_id = 'country/DEU' "
            "AND relation_type = 'member_of' AND target_id = 'groups/WB'",
        )
        is None
    )
    assert _query_one(
        db,
        "SELECT valid_from, valid_until FROM relations WHERE entity_id = 'country/FRA' "
        "AND relation_type = 'member_of' AND target_id = 'groups/WB'",
    ) == ("1960-01-01", "1970-01-01")
    assert _query_one(
        db,
        "SELECT valid_from, valid_until FROM relations WHERE entity_id = 'country/GBR' "
        "AND relation_type = 'member_of' AND target_id = 'groups/WB'",
    ) == ("2001-01-01", None)
    assert _query_one(
        db,
        "SELECT 1 FROM relations WHERE entity_id = 'country/DEU' "
        "AND relation_type = 'part_of' AND target_id = 'groups/WB'",
    ) == (1,)
    assert _query_one(
        db,
        "SELECT 1 FROM relations WHERE entity_id = 'country/DEU' "
        "AND relation_type = 'member_of' AND target_id = 'groups/OTHER'",
    ) == (1,)

    assert _run(db, contribution) == {
        "entities": 0,
        "names": 0,
        "codes": 0,
        "relations": 0,
    }


@pytest.mark.unit
def test_apply_contribution_entity_attrs_merges(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    _seed_entity(db, "country/USA", "United States")
    conn = sqlite3.connect(db)
    conn.execute(
        "UPDATE entities SET attrs_json = ? WHERE entity_id = ?",
        ('{"latitude": "39.8"}', "country/USA"),
    )
    conn.commit()
    conn.close()

    contrib = GraphContribution(
        entities=[
            {
                "entity_id": "country/DEU",
                "entity_type": "geo.country",
                "canonical_name": "Germany",
                "canonical_name_norm": "germany",
                "valid_from": None,
                "valid_until": None,
                "attrs_json": "{}",
            }
        ],
        entity_attrs=[
            {"entity_id": "country/USA", "attrs": {"prominence": 0.95}},
        ],
    )

    _run(db, contrib)

    row = _query_one(
        db, "SELECT attrs_json FROM entities WHERE entity_id = 'country/USA'"
    )
    assert row is not None
    import json as _json

    attrs = _json.loads(row[0])
    assert attrs == {"latitude": "39.8", "prominence": 0.95}


@pytest.mark.unit
def test_apply_contribution_idempotent(tmp_path: Path) -> None:
    db = _make_db(tmp_path)

    contrib = GraphContribution(
        entities=[
            {
                "entity_id": "country/X",
                "entity_type": "geo.country",
                "canonical_name": "X",
                "canonical_name_norm": "x",
                "valid_from": None,
                "valid_until": None,
                "attrs_json": "{}",
            }
        ],
        names=[
            {
                "entity_id": "country/X",
                "name_kind": "alias",
                "value": "Ex",
                "value_norm": "ex",
                "lang": "en",
                "script": "",
                "is_preferred": 0,
            }
        ],
    )

    first = _run(db, contrib)
    assert first["entities"] == 1
    assert first["names"] == 1

    second = _run(db, contrib)
    assert second == {"entities": 0, "names": 0, "codes": 0, "relations": 0}


@pytest.mark.unit
def test_apply_contribution_refuses_nan_in_attributes(tmp_path: Path) -> None:
    contribution = GraphContribution(
        entities=[
            {
                "entity_id": "x/1",
                "entity_type": "geo.region",
                "canonical_name": "X",
                "canonical_name_norm": "x",
                "attrs_json": {"prominence": float("nan")},
            }
        ]
    )
    with pytest.raises(ValueError, match="JSON compliant"):
        _run(_make_db(tmp_path), contribution)


def test_a_preferred_name_takes_the_mark_from_the_others(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    old, new = (
        name_row("country/MEX", name, value_norm=name.casefold(), lang="es")
        for name in ("el País Azteca", "México")
    )
    with connect_sqlite(db) as conn, transaction(conn):
        contribution = GraphContribution(names=[old | {"is_preferred": 1}, new])
        apply_contribution(conn=conn, contribution=contribution)
        contribution = GraphContribution(names=[new | {"is_preferred": 1}])
        apply_contribution(conn=conn, contribution=contribution)
        rows = conn.execute("SELECT value, is_preferred FROM names").fetchall()
    assert dict(map(tuple, rows)) == {"el País Azteca": 0, "México": 1}
