"""Remove the entities a module's catalogue entry excludes from its packaged pack.

``builder/module_catalog.py`` lists excluded IDs, which a full build leaves out.
This applies the same list to an existing pack, then rebuilds the indexes and
reissues ``metadata.json``. Run ``scripts.release.sync_manifest`` afterwards.
"""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from resolvekit.builder.module_catalog import catalog_entries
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
from resolvekit.core.datapack import DataPackMetadata


def apply(folder: Path) -> None:
    """Update the pack in *folder* in place."""
    database = folder / "entities.sqlite"
    meta = DataPackMetadata.from_file(folder / "metadata.json")
    if sha256_file(database) != (meta.checksums or {})["sqlite"]:
        raise ValueError(f"Stale input for {folder}")
    entry = next(e for e in catalog_entries() if e.module_id == meta.module_id)
    with closing(sqlite3.connect(database)) as db, db:
        apply_contribution(
            conn=db,
            contribution=GraphContribution(
                entity_ids_to_delete=list(entry.exclude_entity_ids)
            ),
        )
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="A packaged module directory")
    apply(parser.parse_args().folder)
