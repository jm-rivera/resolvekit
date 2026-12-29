"""Fork safety: constructing Resolver post-fork must work in child process."""

from __future__ import annotations

import json
import multiprocessing
import sqlite3
import sys
import threading
from pathlib import Path

import pytest

import resolvekit as rk
from resolvekit import Resolver
from resolvekit.core.datapack import NORMALIZER_VERSION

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


def _child_resolve(
    datapack_path: str, result_queue: multiprocessing.Queue[int]
) -> None:
    """Run inside a forked child: construct Resolver and resolve."""
    try:
        from resolvekit.core.api import Resolver

        with Resolver.from_datapacks(
            datapack_paths=[Path(datapack_path)], domains=["geo"]
        ) as resolver:
            result = resolver.resolve(text="United States")
        if result.entity_id == "country/USA":
            result_queue.put(0)
        else:
            result_queue.put(1)
    except Exception:
        result_queue.put(2)


@pytest.mark.skipif(sys.platform == "win32", reason="fork not available on Windows")
def test_resolver_works_post_fork(tmp_path: Path) -> None:
    datapack_path = _build_datapack(tmp_path)
    ctx = multiprocessing.get_context("fork")
    q: multiprocessing.Queue[int] = ctx.Queue()
    proc = ctx.Process(target=_child_resolve, args=(str(datapack_path), q))
    proc.start()
    proc.join(timeout=15)

    assert proc.exitcode == 0, f"Child process exited with code {proc.exitcode}"
    assert not q.empty(), "Child did not put a result in the queue"
    exit_code = q.get_nowait()
    assert exit_code == 0, f"Child resolve returned error code {exit_code}"


def _child_resolve_id(resolver: Resolver, text: str, queue) -> None:
    queue.put(resolver.resolve_id(text))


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
        store = resolver.store_for("geo")
        read = store.iter_names
        reading, forked = threading.Event(), threading.Event()

        def iter_names(**options):
            reading.set()
            assert forked.wait(timeout=30)
            return read(**options)

        monkeypatch.setattr(store, "iter_names", iter_names)
        reader = threading.Thread(target=resolver.resolve_id, args=("Lodz",))
        reader.start()
        assert reading.wait(timeout=30)
        monkeypatch.setattr(store, "iter_names", read)

        ctx = multiprocessing.get_context("fork")
        answers = ctx.Queue()
        child = ctx.Process(target=_child_resolve_id, args=(resolver, "Lodz", answers))
        child.start()
        try:
            assert answers.get(timeout=15) == "geo/lodz"
        finally:
            child.kill()
            child.join()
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
