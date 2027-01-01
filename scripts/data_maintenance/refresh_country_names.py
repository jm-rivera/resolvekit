"""Apply the builder's country names, codes and continents to a geo.countries pack.

Adds the countries and sets the codes of ``builder/pipeline/enrich.py``, adds and removes
the names that ``builder/data/formal_names.yaml`` lists, and sets the dates, region and
continent of each country. It checks these sources first, and writes nothing if one has a
mistake. If a row changes, it prints the names added and removed, rebuilds the search
indexes and reissues ``metadata.json``. A name that you delete from the file stays in the
pack: move it to ``removed_names``. Run ``scripts.release.sync_manifest`` afterwards.

With ``--cldr`` it also downloads CLDR, adds its names and marks the preferred name of
each language.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from resolvekit._core.datapack import DataPackMetadata
from resolvekit.builder.containment import build_containment_contribution
from resolvekit.builder.entity_validity import (
    build_entity_validity_contribution,
    load_validity,
    unknown_validity_ids,
)
from resolvekit.builder.formal_names import (
    build_formal_name_contribution,
    build_removed_name_contribution,
    build_short_name_contribution,
    build_shown_name_contribution,
    country_name_problems,
    load_country_names,
)
from resolvekit.builder.pipeline.contribution import GraphContribution
from resolvekit.builder.pipeline.enrich import (
    ADDED_COUNTRIES,
    COUNTRY_CODES,
    build_added_country_contribution,
    build_country_code_contribution,
    build_m49_code_contribution,
    build_multilingual_names_contribution,
)
from resolvekit.builder.source_files import (
    PackNames,
    SourceFileError,
    collect_problems,
    read_pack_names,
)
from scripts.data_maintenance._pack_update import update_pack


def apply(folder: Path, *, cldr: bool = False) -> None:
    """Update the pack in *folder* in place.

    Raises:
        SourceFileError: If a source file has a mistake. Nothing is written then.
        ValueError: If *folder* is not a geo.countries pack.
    """
    if DataPackMetadata.from_file(folder / "metadata.json").module_id != (
        "geo.countries"
    ):
        raise ValueError(f"Not a geo.countries pack: {folder}")
    database = folder / "entities.sqlite"
    held = read_pack_names([database])
    for remark in check_sources(held):
        print(f"Note: {remark}")
    changed = False
    # Each step reads the records, codes and dates that the ones before it wrote.
    for build in (
        build_added_country_contribution,
        build_country_code_contribution,
        build_m49_code_contribution,
        build_entity_validity_contribution,
    ):
        changed |= update_pack(folder, build(database))
    known = held.labels.keys() | ADDED_COUNTRIES.keys()
    names = build_formal_name_contribution(database).names
    containment = build_containment_contribution(database)
    if cldr:
        names += build_multilingual_names_contribution(database).names
    names += build_shown_name_contribution(database).names
    changed |= update_pack(
        folder,
        GraphContribution(
            names=names,
            names_to_delete=build_removed_name_contribution(database).names_to_delete,
            canonical_names=build_short_name_contribution(database).canonical_names,
            relations=[
                row for row in containment.relations if row["entity_id"] in known
            ],
            relations_to_delete=containment.relations_to_delete,
            entity_attrs=containment.entity_attrs,
        ),
    )
    if not changed:
        print("geo.countries unchanged")


def check_sources(held: PackNames) -> list[str]:
    """Check the source files against the pack that they are about to change.

    Args:
        held: The records and names of the pack.

    Returns:
        Remarks that may point to a mistake.

    Raises:
        SourceFileError: If a file has a mistake. It holds every problem found.
    """
    if problems := collect_problems([load_country_names, load_validity]):
        raise SourceFileError(problems)
    problems, remarks = country_name_problems(held, added_countries=ADDED_COUNTRIES)
    known = held.labels.keys() | ADDED_COUNTRIES.keys()
    problems += unknown_validity_ids(known)
    problems += [
        f"enrich.py: COUNTRY_CODES: {entity_id}: the pack has no such country. Correct "
        "the ID"
        for entity_id in COUNTRY_CODES.keys() - known
    ]
    if problems:
        raise SourceFileError(problems)
    return remarks


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="A geo.countries pack directory")
    parser.add_argument("--cldr", action="store_true", help="also read CLDR")
    arguments = parser.parse_args()
    try:
        apply(arguments.folder, cldr=arguments.cldr)
    except SourceFileError as error:
        sys.exit(str(error))
