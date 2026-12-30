"""Apply the builder's country names, codes and continents to a geo.countries pack.

Adds and removes the names that ``builder/data/formal_names.yaml`` lists, sets the codes
of ``builder/pipeline/enrich.py``, and sets the continent of each country. If a row
changes, it rebuilds the search indexes and reissues ``metadata.json``. A name that you
delete from the file stays in the pack: move it to ``removed_names``. Run
``scripts.release.sync_manifest`` afterwards.

With ``--cldr`` it also downloads CLDR, adds its names and marks the preferred name of
each language.
"""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from resolvekit._core.datapack import DataPackMetadata
from resolvekit.builder.containment import build_containment_contribution
from resolvekit.builder.formal_names import (
    build_formal_name_contribution,
    build_removed_name_contribution,
    build_short_name_contribution,
    listed_countries,
)
from resolvekit.builder.pipeline.contribution import GraphContribution
from resolvekit.builder.pipeline.enrich import (
    COUNTRY_CODES,
    build_country_code_contribution,
    build_multilingual_names_contribution,
)
from scripts.data_maintenance._pack_update import update_pack


def apply(folder: Path, *, cldr: bool = False) -> None:
    """Update the pack in *folder* in place.

    Raises:
        ValueError: If *folder* is not a geo.countries pack, or a listed country is not
            in it.
    """
    if DataPackMetadata.from_file(folder / "metadata.json").module_id != (
        "geo.countries"
    ):
        raise ValueError(f"Not a geo.countries pack: {folder}")
    database = folder / "entities.sqlite"
    with closing(sqlite3.connect(database)) as db:
        held = {row[0] for row in db.execute("SELECT entity_id FROM entities")}
    if unknown := (listed_countries() | COUNTRY_CODES.keys()) - held:
        raise ValueError(f"Not in {folder}: {', '.join(sorted(unknown))}")
    names = build_formal_name_contribution(database).names
    if cldr:
        names += build_multilingual_names_contribution(database).names
    update_pack(
        folder,
        GraphContribution(
            names=names,
            names_to_delete=build_removed_name_contribution(database).names_to_delete,
            canonical_names=build_short_name_contribution(database).canonical_names,
            corrected_codes=build_country_code_contribution(database).corrected_codes,
            entity_attrs=build_containment_contribution(database).entity_attrs,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="A geo.countries pack directory")
    parser.add_argument("--cldr", action="store_true", help="also read CLDR")
    arguments = parser.parse_args()
    apply(arguments.folder, cldr=arguments.cldr)
