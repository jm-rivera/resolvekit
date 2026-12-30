"""Apply the builder's country names, codes and continents to a geo.countries pack.

Adds the names of ``builder/data/formal_names.yaml`` and the codes of
``builder/pipeline/enrich.py``, and sets the continent of each country. Then rebuilds
the search indexes and reissues ``metadata.json``. It removes nothing: to take out a
name, rebuild the pack from its sources. Run ``scripts.release.sync_manifest`` afterwards.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from resolvekit._core.datapack import DataPackMetadata
from resolvekit.builder.containment import build_containment_contribution
from resolvekit.builder.formal_names import (
    build_formal_name_contribution,
    build_short_name_contribution,
)
from resolvekit.builder.pipeline.contribution import GraphContribution
from resolvekit.builder.pipeline.enrich import build_country_code_contribution
from scripts.data_maintenance._pack_update import update_pack


def apply(folder: Path) -> None:
    """Update the pack in *folder* in place."""
    if DataPackMetadata.from_file(folder / "metadata.json").module_id != (
        "geo.countries"
    ):
        raise ValueError(f"Not a geo.countries pack: {folder}")
    database = folder / "entities.sqlite"
    codes = build_country_code_contribution(database)
    update_pack(
        folder,
        GraphContribution(
            names=build_formal_name_contribution(database).names,
            canonical_names=build_short_name_contribution(database).canonical_names,
            codes=codes.codes,
            corrected_codes=codes.corrected_codes,
            entity_attrs=build_containment_contribution(database).entity_attrs,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="A geo.countries pack directory")
    apply(parser.parse_args().folder)
