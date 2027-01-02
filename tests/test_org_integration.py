"""Integration tests for org resolution."""

import sqlite3

import pytest

from resolvekit._core.model import ResolutionContext
from resolvekit._core.store import SQLiteEntityStore
from resolvekit._packs.org import OrgPack
from tests.conftest import make_query, single_pack_runner


@pytest.fixture
def org_test_db(tmp_path):
    db_path = tmp_path / "org_test.db"
    conn = sqlite3.connect(db_path)

    conn.executescript(
        """
        CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            canonical_name_norm TEXT NOT NULL,
            valid_from TEXT,
            valid_until TEXT
        );

        CREATE TABLE names (
            entity_id TEXT NOT NULL,
            name_kind TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            lang TEXT,
            is_preferred INTEGER DEFAULT 0
        );

        CREATE TABLE codes (
            entity_id TEXT NOT NULL,
            system TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            PRIMARY KEY (entity_id, system)
        );

        CREATE TABLE relations (
            entity_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            target_id TEXT NOT NULL
        );

        CREATE INDEX idx_codes_lookup ON codes(system, value_norm);
        CREATE INDEX idx_names_lookup ON names(value_norm, name_kind);

        CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);

        -- Test orgs
        INSERT INTO entities VALUES
            ('org/EU', 'org.institution', 'European Union', 'european union', NULL, NULL),
            ('org/WorldBank', 'org.institution', 'World Bank', 'world bank', NULL, NULL),
            ('org/IDA', 'org.institution', 'International Development Association', 'international development association', NULL, NULL),
            ('org/IBRD', 'org.institution', 'International Bank for Reconstruction and Development', 'international bank for reconstruction and development', NULL, NULL);

        INSERT INTO names VALUES
            ('org/EU', 'canonical', 'European Union', 'european union', 'en', 1),
            ('org/EU', 'acronym', 'EU', 'eu', 'en', 0),
            ('org/WorldBank', 'canonical', 'World Bank', 'world bank', 'en', 1),
            ('org/WorldBank', 'short', 'World Bank', 'world bank', 'en', 0),
            ('org/IDA', 'canonical', 'International Development Association', 'international development association', 'en', 1),
            ('org/IDA', 'acronym', 'IDA', 'ida', 'en', 0),
            ('org/IBRD', 'canonical', 'International Bank for Reconstruction and Development', 'international bank for reconstruction and development', 'en', 1),
            ('org/IBRD', 'acronym', 'IBRD', 'ibrd', 'en', 0);

        INSERT INTO codes VALUES
            ('org/EU', 'wikidata', 'Q458', 'q458');

        INSERT INTO relations VALUES
            ('org/IDA', 'subsidiary_of', 'org/WorldBankGroup'),
            ('org/IBRD', 'subsidiary_of', 'org/WorldBankGroup');

        INSERT INTO names_fts(entity_id, value_norm) VALUES
            ('org/EU', 'european union'),
            ('org/EU', 'eu'),
            ('org/WorldBank', 'world bank'),
            ('org/IDA', 'international development association'),
            ('org/IDA', 'ida'),
            ('org/IBRD', 'international bank for reconstruction and development'),
            ('org/IBRD', 'ibrd');
    """
    )

    conn.commit()
    conn.close()
    return db_path


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("EU", "org/EU"),
        ("World Bank", "org/WorldBank"),
        ("IBRD", "org/IBRD"),
        ("Q458", "org/EU"),
        ("European", "org/EU"),
    ],
)
def test_names_acronyms_and_codes_match(org_test_db, text, expected):
    store = SQLiteEntityStore(org_test_db)
    try:
        runner = single_pack_runner(store=store, pack=OrgPack())
        assert (
            runner.resolve(make_query(text), ResolutionContext()).entity_id == expected
        )
    finally:
        store.close()
