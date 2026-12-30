"""Remove the links from countries to published groups in a packaged pack.

The members of a published group are only in the group catalogue. This applies the
rule of ``builder/groups.py`` to an existing geo.countries pack, then rebuilds the
indexes and reissues ``metadata.json``. Run ``scripts.release.sync_manifest``
afterwards.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from resolvekit._core.datapack import DataPackMetadata
from resolvekit.builder.groups import country_links_to_groups
from resolvekit.builder.pipeline.contribution import GraphContribution
from scripts.data_maintenance._pack_update import update_pack


def apply(folder: Path) -> None:
    """Update the pack in *folder* in place."""
    if DataPackMetadata.from_file(folder / "metadata.json").module_id != (
        "geo.countries"
    ):
        raise ValueError(f"Not a geo.countries pack: {folder}")
    links = country_links_to_groups(folder / "entities.sqlite")
    update_pack(folder, GraphContribution(relations_to_delete=links))
    print(f"Removed {len(links)} links", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="A geo.countries pack directory")
    apply(parser.parse_args().folder)
