"""Build the org.channels datapack from the OECD code lists in the repository.

A full org build produces this pack too. The channels come only from the checked-in
lists, so this script makes the pack without a Data Commons fetch. It runs the same
enrichers and the same packaging on an empty staging database, and keeps the links
to entities that the other packs on disk ship.

Rebuilding from the same lists gives the same entities. Build the other org packs
first when they have changed. Run ``scripts.release.sync_manifest`` afterwards.

Run via::

    uv run python -m scripts.build.build_channels
"""

from __future__ import annotations

import argparse
import logging
import tempfile
from pathlib import Path

from resolvekit.builder.datapack_layout import module_pack_dir
from resolvekit.builder.module_catalog import module_entry, module_recipe
from resolvekit.builder.oecd_curation import (
    build_oecd_curation_contribution,
    rows_for,
)
from resolvekit.builder.oecd_dac import build_oecd_contributions
from resolvekit.builder.pipeline.contribution import (
    GraphContribution,
    apply_contribution,
)
from resolvekit.builder.pipeline.packaging import (
    _publish_pack,
    export_domain_datapack,
)
from resolvekit.builder.pipeline.stages import _external_shipped_ids
from resolvekit.builder.sqlite import (
    compute_selected_ids,
    connect_sqlite,
    ensure_sqlite_schema,
    transaction,
)
from resolvekit.core.datapack import DataPackMetadata

logger = logging.getLogger(__name__)

MODULE_ID = "org.channels"
DATA_ROOT = Path(__file__).resolve().parents[2] / "src" / "resolvekit" / "_data"


def build_channels(
    output_dir: Path, *, data_version: str, packs_root: Path = DATA_ROOT
) -> dict[str, float | int]:
    """Write the pack to *output_dir* and return its quality metrics.

    Args:
        output_dir: Module directory to create or replace.
        data_version: Data version to stamp on the pack, such as ``2026.12``.
        packs_root: Datapacks that hold the providers the channels link to.
    """
    recipe = module_recipe(module_entry(MODULE_ID))
    with tempfile.TemporaryDirectory() as temporary:
        staging = Path(temporary) / "org.sqlite"
        ensure_sqlite_schema(staging)
        _apply(staging, build_oecd_contributions(geo_db=None, org_db=staging)["org"])
        _apply(staging, rows_for(build_oecd_curation_contribution([staging]), staging))

        selected = compute_selected_ids(staging, recipe.entity_filter)
        work_dir = Path(temporary) / "pack"
        work_dir.mkdir()
        _, metrics, issues = export_domain_datapack(
            domain=recipe.domain,
            source_db=staging,
            output_dir=work_dir,
            entity_filter=recipe.entity_filter,
            recipe=recipe,
            version=data_version,
            data_version=data_version,
            selected_ids=selected,
            allowed_targets=selected
            | _external_shipped_ids(
                datapacks_root=packs_root, exclude_module_ids={MODULE_ID}
            ),
        )
        if issues:
            raise ValueError(issues)
        _publish_pack(work_dir=work_dir, output_path=output_dir)
    return metrics


def _apply(database: Path, contribution: GraphContribution) -> None:
    with connect_sqlite(database, busy_timeout_ms=30000) as conn, transaction(conn):
        apply_contribution(conn=conn, contribution=contribution)


def _released_version() -> str:
    """Return the data version of the packs beside this one."""
    providers = module_pack_dir(datapacks_root=DATA_ROOT, module_id="org.providers")
    version = DataPackMetadata.from_file(providers / "metadata.json").data_version
    if version is None:
        raise ValueError("org.providers has no data version")
    return version


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # The provider crosswalk names geo records, which this build does not need.
    logging.getLogger("resolvekit.builder.oecd_dac").setLevel(logging.ERROR)
    target = module_pack_dir(datapacks_root=DATA_ROOT, module_id=MODULE_ID)
    logger.info("%s", build_channels(target, data_version=_released_version()))
