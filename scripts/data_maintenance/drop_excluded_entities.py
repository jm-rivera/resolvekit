"""Remove the entities a module's catalogue entry excludes from its packaged pack.

``builder/module_catalog.py`` lists excluded IDs, which a full build leaves out.
This applies the same list to an existing pack, then rebuilds the indexes and
reissues ``metadata.json``. Run ``scripts.release.sync_manifest`` afterwards.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from resolvekit.builder.module_catalog import catalog_entries
from resolvekit.builder.pipeline.contribution import GraphContribution
from resolvekit.core.datapack import DataPackMetadata
from scripts.data_maintenance._pack_update import update_pack


def apply(folder: Path) -> None:
    """Update the pack in *folder* in place."""
    module_id = DataPackMetadata.from_file(folder / "metadata.json").module_id
    entry = next(e for e in catalog_entries() if e.module_id == module_id)
    update_pack(
        folder, GraphContribution(entity_ids_to_delete=list(entry.exclude_entity_ids))
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="A packaged module directory")
    apply(parser.parse_args().folder)
