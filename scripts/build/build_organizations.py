"""Rebuild the organization records in the packaged datapacks from the curated lists.

A full build joins the records of each organization and packages every module. This
script runs the same steps on the packs in ``src/resolvekit/_data``, without a Data
Commons fetch. Use it after a change to the OECD lists, ``oecd_curation.yaml``,
``institutions.yaml``, ``organization_names.yaml``,
``_core/linking/data/retired_ids.json`` or the IDs that ``builder/module_catalog.py``
excludes.

It writes only the packs whose rows change, so a second run changes nothing. Run
``scripts.release.sync_manifest`` afterwards.

Run via::

    uv run python -m scripts.build.build_organizations
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import tempfile
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

from resolvekit.builder.datapack_layout import module_pack_dir
from resolvekit.builder.module_catalog import module_entry, module_recipe
from resolvekit.builder.oecd_dac import INSTITUTION_ENTITY_TYPE
from resolvekit.builder.pipeline.enrich import enrich_organizations
from resolvekit.builder.pipeline.packaging import (
    _publish_pack,
    export_domain_datapack,
)
from resolvekit.builder.sqlite import (
    compute_selected_ids,
    connect_sqlite,
    ensure_sqlite_schema,
    transaction,
)
from resolvekit._core.datapack import DataPackMetadata
from resolvekit._core.linking.retired import retired_ids

logger = logging.getLogger(__name__)

DATA_ROOT = Path(__file__).resolve().parents[2] / "src" / "resolvekit" / "_data"

# Every pack that ships with the package and can hold or link to an organization.
MODULES = {
    "geo": ("geo.continental_unions", "geo.continents", "geo.countries", "geo.regions"),
    "org": (
        "org.channels",
        "org.companies",
        "org.data_sources",
        "org.governments",
        "org.institutions",
        "org.political_parties",
    ),
}
_TABLES = ("entities", "names", "codes", "relations")
_COLUMNS = {
    "entities": "entity_id, entity_type, canonical_name, canonical_name_norm,"
    " valid_from, valid_until, attrs_json",
    "names": "entity_id, name_kind, value, value_norm, lang, script, is_preferred",
    "codes": "entity_id, system, value, value_norm",
    "relations": "entity_id, relation_type, target_id, valid_from, valid_until",
}


def rebuild(root: Path, *, output: Path | None = None) -> list[str]:
    """Rebuild the packs under *root* and return the modules that changed.

    Args:
        root: Directory of datapacks, laid out as ``<domain>/<module>``.
        output: Where to write the changed packs. They replace those in *root* by
            default.
    """
    changed = []
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        staging = {domain: work / f"{domain}.sqlite" for domain in MODULES}
        for domain, database in staging.items():
            ensure_sqlite_schema(database)
            for pack in sorted((root / domain).glob("*/metadata.json")):
                metadata = DataPackMetadata.from_file(pack)
                if metadata.distribution != "remote":
                    _copy_rows(pack.with_name("entities.sqlite"), database)
        enrich_organizations(staging)

        selected = {
            module: compute_selected_ids(
                staging[domain], module_recipe(module_entry(module)).entity_filter
            )
            for domain, modules in MODULES.items()
            for module in modules
        }
        targets = _linked_ids(staging.values()) - retired_ids().keys()
        version = _data_version(root)
        for domain, modules in MODULES.items():
            for module in modules:
                pack = work / module
                pack.mkdir()
                recipe = module_recipe(module_entry(module))
                target = module_pack_dir(datapacks_root=root, module_id=module)
                database, _, issues = export_domain_datapack(
                    domain=domain,
                    source_db=staging[domain],
                    output_dir=pack,
                    entity_filter=recipe.entity_filter,
                    recipe=recipe,
                    version=version,
                    data_version=version,
                    selected_ids=selected[module],
                    allowed_targets=targets,
                    calibrator_source_path=target / f"{domain}_calibrator.json"
                    if recipe.include_calibrator
                    else None,
                )
                if issues:
                    raise ValueError(f"{module}: {issues}")
                if _content(database) != _content(target / "entities.sqlite"):
                    destination = module_pack_dir(
                        datapacks_root=output or root, module_id=module
                    )
                    _publish_pack(work_dir=pack, output_path=destination)
                    changed.append(module)
    return changed


def _copy_rows(source: Path, target: Path) -> None:
    with connect_sqlite(target) as conn:
        conn.execute("ATTACH DATABASE ? AS pack", (str(source),))
        with transaction(conn):
            for table in _TABLES:
                columns = _COLUMNS[table]
                conn.execute(
                    f"INSERT INTO {table} ({columns}) SELECT {columns} FROM pack.{table}"
                )
        conn.execute("DETACH DATABASE pack")


def _linked_ids(databases: Iterable[Path]) -> set[str]:
    linked = set()
    for database in databases:
        with connect_sqlite(database) as conn:
            linked.update(
                row[0] for row in conn.execute("SELECT DISTINCT target_id FROM relations")
            )
    return linked


def _content(database: Path) -> list[set[tuple[object, ...]]] | None:
    if not database.exists():
        return None
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as conn:
        return [
            set(conn.execute(f"SELECT {_COLUMNS[table]} FROM {table}"))
            for table in _TABLES
        ]


def _data_version(root: Path) -> str:
    """Return the data version of the packs beside the organizations."""
    countries = module_pack_dir(datapacks_root=root, module_id="geo.countries")
    version = DataPackMetadata.from_file(countries / "metadata.json").data_version
    if version is None:
        raise ValueError("geo.countries has no data version")
    return version


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DATA_ROOT)
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logger.info("changed: %s", ", ".join(rebuild(arguments.root)) or "nothing")
