"""Apply builder rows to a packaged datapack and reissue its metadata."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from resolvekit._core.datapack import DataPackMetadata
from resolvekit.builder.pipeline.contribution import (
    GraphContribution,
    apply_contribution,
)
from resolvekit.builder.sqlite import (
    build_symspell_dictionary,
    rebuild_fts,
    validate_domain_db,
)
from resolvekit.builder.utils import sha256_file


def update_pack(folder: Path, contribution: GraphContribution) -> None:
    """Write *contribution* to the pack in *folder*, then rebuild its indexes.

    Leaves the files as they are if no row changes.

    Raises ``ValueError`` when the database does not match its metadata.
    """
    database = folder / "entities.sqlite"
    meta = DataPackMetadata.from_file(folder / "metadata.json")
    if sha256_file(database) != (meta.checksums or {})["sqlite"]:
        raise ValueError(f"Stale input for {folder}")
    with closing(sqlite3.connect(database)) as db, db:
        before = _rows(db)
        apply_contribution(conn=db, contribution=contribution)
        if _rows(db) == before:
            db.rollback()
            print(meta.module_id, "unchanged", flush=True)
            return
    with closing(sqlite3.connect(database)) as db:
        # Before the index, which refers to rows that VACUUM can number again.
        db.execute("VACUUM")
    rebuild_fts(database)
    metrics, errors = validate_domain_db(database, allow_external_relation_targets=True)
    if errors:
        raise ValueError(errors)
    build_symspell_dictionary(database, folder / "symspell.dict")
    checksums = {
        kind: sha256_file(folder / name)
        for kind, name in {"sqlite": database.name, **(meta.artifacts or {})}.items()
    }
    meta.model_copy(
        update={
            "build_timestamp": datetime.now(UTC).isoformat(),
            "checksums": checksums,
            "quality_metrics": metrics,
        }
    ).to_file(folder / "metadata.json")
    print(meta.module_id, checksums["sqlite"], flush=True)


def _rows(db: sqlite3.Connection) -> list[set[tuple[object, ...]]]:
    return [
        set(db.execute(f"SELECT * FROM {table}"))
        for table in ("entities", "names", "codes", "relations")
    ]
