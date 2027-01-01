"""Apply the names and countries of ``builder/data/regions.yaml`` to a geo.regions pack.

If a row changes, it prints the names added, rebuilds the search indexes and reissues
``metadata.json``. A name or a country that you delete from the file stays in the pack:
restore the pack from git and run this again. Run ``scripts.release.sync_manifest``
afterwards.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from resolvekit._core.datapack import DataPackMetadata
from resolvekit.builder.regions import build_region_contribution, load_regions
from resolvekit.builder.source_files import SourceFileError, read_pack_names
from scripts.data_maintenance._pack_update import update_pack


def apply(folder: Path) -> None:
    """Update the pack in *folder* in place.

    Raises:
        SourceFileError: If the source file has a mistake. Nothing is written then.
        ValueError: If *folder* is not a geo.regions pack.
    """
    if DataPackMetadata.from_file(folder / "metadata.json").module_id != "geo.regions":
        raise ValueError(f"Not a geo.regions pack: {folder}")
    database = folder / "entities.sqlite"
    regions = load_regions()
    known = read_pack_names([database]).labels.keys()
    if unknown := [*(regions.names.keys() | regions.countries.keys()) - known]:
        raise SourceFileError(
            [
                f"regions.yaml: {region}: the pack has no such region. Correct the ID"
                for region in sorted(unknown)
            ]
        )
    if not update_pack(folder, build_region_contribution(database)):
        print("geo.regions unchanged")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="A geo.regions pack directory")
    try:
        apply(parser.parse_args().folder)
    except SourceFileError as error:
        sys.exit(str(error))
