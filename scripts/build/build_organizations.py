"""Rebuild the organization records in the packaged datapacks from the curated lists.

A full build joins the records of each organization and packages every module. This
script runs the same steps on the packs in ``src/resolvekit/_data``, without a Data
Commons fetch. Use it after a change to the OECD lists, ``oecd_curation.yaml``,
``institutions.yaml``, ``organization_names.yaml``, ``company_countries.yaml``,
``_core/linking/data/retired_ids.json``, the types in ``groups.yaml``, or the IDs that
``builder/module_catalog.py`` lists.

It checks the source files first, and writes nothing if one has a mistake. It writes only
the packs whose rows change, and logs the names added and removed, so a second run
changes nothing. Run
``scripts.release.sync_manifest`` afterwards.

Run via::

    uv run python -m scripts.build.build_organizations
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
import tempfile
from collections.abc import Iterable, Mapping
from contextlib import closing
from pathlib import Path

from resolvekit.builder.datapack_layout import module_pack_dir
from resolvekit.builder.institutions import (
    check_retired_ids,
    load_institutions,
    load_organization_names,
    organization_problems,
    retired_id_problems,
)
from resolvekit.builder.module_catalog import module_entry, module_recipe
from resolvekit.builder.oecd_curation import load_curation, unknown_curated_ids
from resolvekit.builder.organization_countries import load_company_countries
from resolvekit.builder.pipeline.enrich import enrich_organizations
from resolvekit.builder.pipeline.packaging import (
    _publish_pack,
    export_domain_datapack,
)
from resolvekit.builder.source_files import (
    PackNames,
    SourceFileError,
    collect_problems,
    read_pack_names,
)
from resolvekit.builder.sqlite import (
    compute_selected_ids,
    connect_sqlite,
    ensure_sqlite_schema,
    transaction,
)
from resolvekit._core.datapack import DataPackMetadata
from resolvekit._core.linking.retired import retired_ids
from scripts.data_maintenance._pack_update import NameKey, name_changes, read_names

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

    Raises:
        SourceFileError: If a source file has a mistake. Nothing is written then.
    """
    if problems := collect_problems(
        [
            load_institutions,
            load_organization_names,
            load_curation,
            load_company_countries,
            check_retired_ids,
        ]
    ):
        raise SourceFileError(problems)
    changed: dict[str, Path] = {}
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
        _check_sources(staging, shipped=set().union(*selected.values()))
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
                    changed[module] = pack
                    for line in name_changes(
                        _names(target / "entities.sqlite"), _names(database)
                    ):
                        logger.info("%s: %s", module, line.strip())
        for module, pack in changed.items():
            _publish_pack(
                work_dir=pack,
                output_path=module_pack_dir(
                    datapacks_root=output or root, module_id=module
                ),
            )
    return [*changed]


def _check_sources(staging: Mapping[str, Path], *, shipped: set[str]) -> None:
    """Compare the source files with the records of the build.

    Args:
        staging: The database of each domain, with the source files applied.
        shipped: The IDs that the packs will hold.
    """
    codes: dict[str, dict[str, str]] = {}
    for database in staging.values():
        with closing(sqlite3.connect(database)) as conn:
            for (entity_id,) in conn.execute("SELECT entity_id FROM entities"):
                codes.setdefault(entity_id, {})
            for entity_id, system, value in conn.execute(
                "SELECT entity_id, system, value FROM codes"
            ):
                codes[entity_id][system] = value
    everything = read_pack_names(staging.values())
    packs = PackNames(
        labels=everything.labels,
        types={one: everything.types[one] for one in shipped},
        names={
            key: frozenset(row for row in holders if row[0] in shipped)
            for key, holders in everything.names.items()
        },
    )
    wrong_rows, notes = retired_id_problems(shipped, codes)
    problems = [
        *organization_problems(packs),
        *wrong_rows,
        *unknown_curated_ids(codes),
    ]
    if problems:
        raise SourceFileError(problems)
    for line in notes:
        logger.info("note: %s", line)


def _names(database: Path) -> set[NameKey]:
    if not database.exists():
        return set()
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as conn:
        return read_names(conn)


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
    try:
        modules = rebuild(arguments.root)
    except SourceFileError as error:
        sys.exit(str(error))
    logger.info("changed: %s", ", ".join(modules) or "nothing")
