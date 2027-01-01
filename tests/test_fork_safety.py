"""Fork safety: constructing Resolver post-fork must work in child process."""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
from pathlib import Path

import pytest

import resolvekit as rk
from resolvekit import Resolver
from resolvekit._core.datapack import NORMALIZER_VERSION

# The fixture records each connection of the parent that a child closes.
from tests.core.test_fork_pools import (
    _run_in_child,
    track_connections,  # noqa: F401 (registers the fixture in this module)
)


def _build_datapack(tmp_path: Path) -> Path:
    db_path = tmp_path / "entities.sqlite"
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
        CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);
        INSERT INTO entities VALUES
            ('country/USA', 'geo.country', 'United States', 'united states', NULL, NULL);
        INSERT INTO codes VALUES
            ('country/USA', 'iso2', 'US', 'us'),
            ('country/USA', 'iso3', 'USA', 'usa');
        INSERT INTO names VALUES
            ('country/USA', 'canonical', 'United States', 'united states', 'en', 1);
        INSERT INTO names_fts(entity_id, value_norm) VALUES
            ('country/USA', 'united states');
        """
    )
    conn.commit()
    conn.close()

    (tmp_path / "metadata.json").write_text(
        json.dumps(
            {
                "datapack_id": "geo_fork_test_v1",
                "module_id": "geo.countries",
                "domain_pack_id": "geo",
                "entity_schema_version": "1.0",
                "feature_schema_version": "geo.features.v1",
                "normalizer_version": NORMALIZER_VERSION,
                "index_versions": {"fts": "fts5", "symspell": None},
                "build_timestamp": "2024-01-15T10:00:00Z",
                "source_datasets": ["test-fixture"],
            }
        )
    )
    return tmp_path


@pytest.mark.skipif(sys.platform == "win32", reason="fork not available on Windows")
def test_resolver_works_post_fork(tmp_path: Path) -> None:
    datapack_path = _build_datapack(tmp_path)

    def resolve() -> str | None:
        with Resolver.from_datapacks(datapack_paths=[datapack_path]) as resolver:
            return resolver.resolve_id("United States")

    assert _run_in_child(resolve) == (0, "country/USA")


@pytest.mark.skipif(sys.platform == "win32", reason="fork not available on Windows")
def test_child_forked_while_accented_names_are_read(monkeypatch) -> None:
    """The child must not wait for a read that only its parent can finish."""
    with Resolver.from_records(
        [{"id": "lodz", "name": "Łódź"}],
        domain="geo",
        id="id",
        name="name",
        cache=False,
        warm=False,
    ) as resolver:
        store = resolver._runner.store_for_domain("geo")
        read = store.bulk_get_entities
        reading, forked = threading.Event(), threading.Event()

        def bulk_get_entities(entity_ids):
            reading.set()
            assert forked.wait(timeout=30)
            return read(entity_ids)

        monkeypatch.setattr(store, "bulk_get_entities", bulk_get_entities)
        reader = threading.Thread(target=resolver.resolve_id, args=("Lodz",))
        reader.start()
        assert reading.wait(timeout=30)
        monkeypatch.setattr(store, "bulk_get_entities", read)

        try:
            answer = _run_in_child(lambda: resolver.resolve_id("Lodz"))
            assert answer == (0, "geo/lodz")
        finally:
            forked.set()
            reader.join()


@pytest.mark.skipif(sys.platform == "win32", reason="fork not available on Windows")
def test_child_leaves_the_connections_of_the_default_resolver_open():
    """The child drops the inherited default before it does anything else."""
    rk.reset()
    try:
        assert rk.resolve_id("France") == "country/FRA"
        for thread in threading.enumerate():
            # The warm-up thread would keep the resolver alive in the child.
            if thread.name == "resolvekit-warm":
                thread.join()

        exitcode, result = _run_in_child(lambda: rk.resolve_id("Germany"), rk.reset)

        assert exitcode == 0
        assert result == "country/DEU"
        assert rk.resolve_id("Kenya") == "country/KEN"
    finally:
        rk.reset()
