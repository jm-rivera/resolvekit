"""Apply the builder's region rules to a packaged geo.countries pack.

Rewrites the ``contained_in`` edges and the ``continent`` that
``builder/containment.py`` derives for countries, then rebuilds the search indexes
and reissues ``metadata.json``. Names, codes and other relations stay as they are.
Run ``scripts.release.sync_manifest`` afterwards.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from resolvekit._core.datapack import DataPackMetadata
from resolvekit.builder.containment import build_containment_contribution
from resolvekit.builder.pipeline.contribution import GraphContribution
from scripts.data_maintenance._pack_update import update_pack


def country_edges(database: Path) -> GraphContribution:
    """Return the builder's containment changes for the countries in *database*.

    The builder also mints M.49 regions, which belong to geo.regions.
    """
    contribution = build_containment_contribution(database)
    regions = {row["entity_id"] for row in contribution.entities}
    return GraphContribution(
        relations=[r for r in contribution.relations if r["entity_id"] not in regions],
        relations_to_delete=contribution.relations_to_delete,
        entity_attrs=contribution.entity_attrs,
    )


def apply(folder: Path) -> None:
    """Update the pack in *folder* in place."""
    if DataPackMetadata.from_file(folder / "metadata.json").module_id != (
        "geo.countries"
    ):
        raise ValueError(f"Not a geo.countries pack: {folder}")
    if not update_pack(folder, country_edges(folder / "entities.sqlite")):
        print("geo.countries unchanged")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="A geo.countries pack directory")
    apply(parser.parse_args().folder)
