"""The prepared indexes of names: one for each large DataPack, and those in the package."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

from resolvekit._core.api.loading.module_catalog import ON_REQUEST_MODULE_IDS
from resolvekit._core.datapack import DataPackLoader
from resolvekit._core.engine.name_index import (
    build_index,
    digest_of_packs,
    shipped_index_file,
)
from resolvekit._core.model import EntityRecord
from resolvekit._core.store import SQLiteEntityStore
from resolvekit._core.store.composed_sqlite import compose_base_module_store
from resolvekit.builder.datapack_layout import module_pack_dir
from resolvekit.builder.utils import sha256_file

NAMES_FILE = "entities.names"


def write_name_file(database: Path, output: Path, *, beside: Sequence[Path]) -> None:
    """Write the index of the names in *database*.

    Without the file, a resolver builds the index the first time that it reads the
    pack, which takes a minute and over 1 GB of memory for the towns.

    Args:
        database: The database of the pack.
        output: The file to write.
        beside: The databases of the packs that its records refer to, such as those
            with the regions of its towns.
    """
    with closing(SQLiteEntityStore(database, shipped=True)) as store:
        others = [SQLiteEntityStore(path, shipped=True) for path in beside]

        def read(ids: list[str]) -> dict[str, EntityRecord]:
            found: dict[str, EntityRecord] = {}
            for other in reversed(others):
                found |= other.bulk_get_entities(ids)
            return found

        try:
            build_index(store, store.all_entity_ids(), read=read).save(
                output, source=sha256_file(database)
            )
        finally:
            for other in others:
                other.close()


def write_shipped_indexes(data_root: Path, *, check: bool = False) -> list[Path]:
    """Write the indexes that come with the package, and return those that changed.

    There is one for the packs of each domain that a resolver opens by default, and one for the
    countries alone, which every resolver without countries reads.

    Args:
        data_root: The folder with the packs and their manifest.
        check: Only compare, and write nothing.
    """
    modules: dict[str, list[str]] = {}
    for entry in json.loads((data_root / "manifest.json").read_bytes())["modules"]:
        name = entry["module_id"]
        if entry["distribution"] == "bundled" and name not in ON_REQUEST_MODULE_IDS:
            modules.setdefault(entry["domain"], []).append(name)
    changed = []
    with tempfile.TemporaryDirectory() as folder:
        new = Path(folder) / NAMES_FILE
        for domain, listed in [*modules.items(), ("geo", ["geo.countries"])]:
            path = data_root / _save_index(domain, listed, data_root, new)
            if path.is_file() and path.read_bytes() == new.read_bytes():
                continue
            changed.append(path)
            if not check:
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(new.read_bytes())
    return changed


def _save_index(domain: str, modules: list[str], data_root: Path, new: Path) -> str:
    """Write the index of some packs to *new*, and return its place in *data_root*."""
    packs = [
        DataPackLoader().load(module_pack_dir(module_id=name, datapacks_root=data_root))
        for name in modules
    ]
    with closing(compose_base_module_store(domain=domain, loaded_packs=packs)) as store:
        source = store.name_source
        assert source is not None
        index = build_index(store, store.all_entity_ids())
        index.save(new, source=digest_of_packs(source.packs))
        return shipped_index_file(domain, source.packs)
