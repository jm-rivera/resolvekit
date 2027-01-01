"""The prepared index of the names of a large DataPack."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

from resolvekit._core.engine.name_index import build_index
from resolvekit._core.model import EntityRecord
from resolvekit._core.store import SQLiteEntityStore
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
