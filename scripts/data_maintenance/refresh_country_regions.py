"""Apply the builder's region rules to a packaged geo.countries pack.

Rewrites the ``contained_in`` edges that ``builder/containment.py`` derives for
countries, then rebuilds the search indexes and reissues ``metadata.json``.
Names, codes and other relations stay as they are. Run
``scripts.release.sync_manifest`` afterwards.
"""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from resolvekit.builder.containment import build_containment_contribution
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


def country_edges(database: Path) -> GraphContribution:
    """Return the builder's containment changes for the countries in *database*.

    The builder also mints M.49 regions, which belong to geo.regions.
    """
    contribution = build_containment_contribution(database)
    regions = {row["entity_id"] for row in contribution.entities}
    return GraphContribution(
        relations=[r for r in contribution.relations if r["entity_id"] not in regions],
        relations_to_delete=contribution.relations_to_delete,
    )


def apply(folder: Path) -> None:
    """Update the pack in *folder* in place."""
    database = folder / "entities.sqlite"
    meta = DataPackMetadata.from_file(folder / "metadata.json")
    if (
        meta.module_id != "geo.countries"
        or sha256_file(database) != (meta.checksums or {})["sqlite"]
    ):
        raise ValueError(f"Stale input for {folder}")
    with closing(sqlite3.connect(database)) as db, db:
        apply_contribution(conn=db, contribution=country_edges(database))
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
    parser.add_argument("folder", type=Path, help="A geo.countries pack directory")
    apply(parser.parse_args().folder)
