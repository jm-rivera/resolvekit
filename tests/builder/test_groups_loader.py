"""Tests for the groups enricher (builder/groups.py)."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import yaml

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

_SEED_COUNTRIES = [
    ("country/DEU", "Germany", "DEU"),
    ("country/FRA", "France", "FRA"),
    ("country/GBR", "United Kingdom", "GBR"),
]


def _build_staging_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "geo.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(_SCHEMA)
    for eid, name, iso3 in _SEED_COUNTRIES:
        conn.execute(
            "INSERT OR IGNORE INTO entities VALUES (?, 'geo.country', ?, ?, NULL, NULL, NULL)",
            (eid, name, name.lower()),
        )
        conn.execute(
            "INSERT OR IGNORE INTO codes VALUES (?, 'iso3', ?, ?)",
            (eid, iso3, iso3.lower()),
        )
    conn.commit()
    conn.close()
    return db_path


def _minimal_groups_yaml(tmp_path: Path, groups_data: list[dict[str, Any]]) -> Path:
    path = tmp_path / "groups.yaml"
    path.write_text(yaml.dump({"version": 1, "groups": groups_data}))
    return path


def _run_enrich_groups(db_path: Path, groups_yaml_path: Path) -> None:
    """Build and apply the group contribution with the YAML path patched."""
    from resolvekit.builder import groups as groups_module
    from resolvekit.builder.pipeline.contribution import apply_contribution
    from resolvekit.builder.sqlite.context import connect_sqlite, transaction

    original = groups_module._GROUPS_YAML_PATH
    groups_module._GROUPS_YAML_PATH = groups_yaml_path
    try:
        contrib = groups_module.build_group_contribution(db_path)
        with connect_sqlite(db_path, busy_timeout_ms=30000) as conn, transaction(conn):
            apply_contribution(conn=conn, contribution=contrib)
    finally:
        groups_module._GROUPS_YAML_PATH = original


@pytest.mark.unit
def test_enrich_groups_inserts_entities(tmp_path: Path) -> None:
    db_path = _build_staging_db(tmp_path)
    yaml_path = _minimal_groups_yaml(
        tmp_path,
        [
            {
                "id": "groups/TEST_ORG",
                "type": "geo.organization",
                "canonical_name": "Test Organisation",
                "aliases": ["TEST"],
                "snapshot": False,
            }
        ],
    )
    _run_enrich_groups(db_path, yaml_path)

    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT entity_type, canonical_name FROM entities WHERE entity_id = ?",
        ("groups/TEST_ORG",),
    ).fetchone()
    conn.close()

    assert row is not None
    assert row[0] == "geo.organization"
    assert row[1] == "Test Organisation"


@pytest.mark.unit
def test_enrich_groups_inserts_aliases(tmp_path: Path) -> None:
    db_path = _build_staging_db(tmp_path)
    yaml_path = _minimal_groups_yaml(
        tmp_path,
        [
            {
                "id": "groups/TEST_ORG",
                "type": "geo.organization",
                "canonical_name": "Test Organisation",
                "aliases": ["TEST", "T.E.S.T."],
                "snapshot": False,
            }
        ],
    )
    _run_enrich_groups(db_path, yaml_path)

    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT value FROM names WHERE entity_id = ? AND name_kind = 'alias'",
        ("groups/TEST_ORG",),
    ).fetchall()
    conn.close()

    aliases = {r[0] for r in rows}
    assert "TEST" in aliases
    assert "T.E.S.T." in aliases


@pytest.mark.unit
def test_enrich_groups_idempotent(tmp_path: Path) -> None:
    db_path = _build_staging_db(tmp_path)
    yaml_path = _minimal_groups_yaml(
        tmp_path,
        [
            {
                "id": "groups/TEST_ORG",
                "type": "geo.organization",
                "canonical_name": "Test Organisation",
                "aliases": ["TEST"],
                "snapshot": False,
            }
        ],
    )

    _run_enrich_groups(db_path, yaml_path)

    conn = sqlite3.connect(db_path)
    entities_after_first = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    names_after_first = conn.execute("SELECT COUNT(*) FROM names").fetchone()[0]
    relations_after_first = conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0]
    conn.close()

    _run_enrich_groups(db_path, yaml_path)

    conn = sqlite3.connect(db_path)
    assert (
        conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        == entities_after_first
    )
    assert conn.execute("SELECT COUNT(*) FROM names").fetchone()[0] == names_after_first
    assert (
        conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0]
        == relations_after_first
    )
    conn.close()


@pytest.mark.unit
def test_enrich_groups_removes_country_links_to_published_groups(
    tmp_path: Path,
) -> None:
    """Only the catalogue holds which countries belong to a published group."""
    db_path = _build_staging_db(tmp_path)
    kept = {
        # Geography, and another country.
        ("country/FRA", "contained_in", "m49/155"),
        ("country/GLP", "contained_in", "country/FRA"),
        # A category that no list publishes.
        ("country/FRA", "contained_in", "DAC/CountriesUnallocatedByIncome"),
        # A place in an outermost region, and a region of a group.
        ("geo/place", "contained_in", "EuropeanUnion"),
        ("undata-geo/G00404100", "contained_in", "undata-geo/G00404000"),
        # Another kind of link.
        ("country/FRA", "shares_code:dcid", "EuropeanUnion"),
    }
    removed = {
        ("country/DEU", "member_of", "groups/NATO"),
        ("country/DEU", "member_of", "EuropeanUnion"),
        ("country/DEU", "contained_in", "EuropeanUnion"),
        # Records that stand for the groups OECD and OECD.DAC.
        ("country/DEU", "contained_in", "undata-geo/G00406000"),
        ("country/DEU", "contained_in", "DAC/DacMembers"),
    }
    conn = sqlite3.connect(db_path)
    conn.executemany(
        "INSERT INTO entities VALUES (?, ?, 'name', 'name', NULL, NULL, NULL)",
        [
            ("country/GLP", "geo.country"),
            ("geo/place", "geo.admin2"),
            ("undata-geo/G00404100", "geo.region"),
        ],
    )
    conn.executemany(
        "INSERT INTO relations VALUES (?, ?, ?, NULL, NULL)", kept | removed
    )
    conn.commit()
    conn.close()

    _run_enrich_groups(db_path, _minimal_groups_yaml(tmp_path, []))

    conn = sqlite3.connect(db_path)
    links = conn.execute(
        "SELECT entity_id, relation_type, target_id FROM relations"
    ).fetchall()
    conn.close()
    assert set(links) == kept


@pytest.mark.unit
def test_enrich_groups_snapshot_entity_attrs_json(tmp_path: Path) -> None:
    db_path = _build_staging_db(tmp_path)
    yaml_path = _minimal_groups_yaml(
        tmp_path,
        [
            {
                "id": "groups/SNAP28",
                "type": "geo.organization",
                "canonical_name": "Snapshot Group 28",
                "aliases": ["SNAP28"],
                "snapshot": True,
            }
        ],
    )
    _run_enrich_groups(db_path, yaml_path)

    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT attrs_json FROM entities WHERE entity_id = 'groups/SNAP28'"
    ).fetchone()
    conn.close()

    import json

    assert row is not None
    attrs = json.loads(row[0])
    assert attrs.get("snapshot") is True


@pytest.mark.unit
def test_a_country_link_to_a_retired_group_id_is_removed(tmp_path: Path) -> None:
    db_path = _build_staging_db(tmp_path)
    country = _SEED_COUNTRIES[0][0]
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO relations (entity_id, relation_type, target_id)"
            " VALUES (?, 'member_of', ?)",
            [(country, "World_Trade_Organization"), (country, "example/other")],
        )
    _run_enrich_groups(db_path, _minimal_groups_yaml(tmp_path, []))
    with closing(sqlite3.connect(db_path)) as conn:
        targets = conn.execute("SELECT target_id FROM relations").fetchall()
    assert targets == [("example/other",)]
