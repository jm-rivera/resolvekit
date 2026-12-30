"""Apply builder rows to a packaged datapack and reissue its metadata."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Collection, Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from resolvekit._core.datapack import DataPackMetadata
from resolvekit.builder.pipeline.contribution import (
    GraphContribution,
    apply_contribution,
)
from resolvekit.builder.sqlite import (
    build_symspell_dictionary,
    rebuild_fts,
    validate_domain_db,
)
from resolvekit.builder.utils import sha256_file

# A summary of changed names writes out this many records, and this many names of each.
_RECORDS_SHOWN = 20
_NAMES_SHOWN = 5

# The entity ID, language and text of a name.
type NameKey = tuple[str, str, str]


def update_pack(folder: Path, contribution: GraphContribution) -> bool:
    """Write *contribution* to the pack in *folder*, then rebuild its indexes.

    Prints the names that were added and removed. Leaves the files as they are if no row
    changes.

    Returns whether the pack changed.

    Raises ``ValueError`` when the database does not match its metadata.
    """
    database = folder / "entities.sqlite"
    meta = DataPackMetadata.from_file(folder / "metadata.json")
    if sha256_file(database) != (meta.checksums or {})["sqlite"]:
        raise ValueError(f"Stale input for {folder}")
    with closing(sqlite3.connect(database)) as db, db:
        before = _rows(db)
        names = read_names(db)
        apply_contribution(conn=db, contribution=contribution)
        if _rows(db) == before:
            db.rollback()
            return False
        changes = [*name_changes(names, read_names(db))]
    with closing(sqlite3.connect(database)) as db:
        # Before the index, which refers to rows that VACUUM can number again.
        db.execute("VACUUM")
    rebuild_fts(database)
    metrics, errors = validate_domain_db(database, allow_external_relation_targets=True)
    if errors:
        raise ValueError(errors)
    build_symspell_dictionary(database, folder / "symspell.dict")
    checksums = {
        kind: sha256_file(folder / name)
        for kind, name in {"sqlite": database.name, **(meta.artifacts or {})}.items()
    }
    meta.model_copy(
        update={
            "build_timestamp": datetime.now(UTC).isoformat(),
            "checksums": checksums,
            "quality_metrics": metrics,
        }
    ).to_file(folder / "metadata.json")
    print(meta.module_id, checksums["sqlite"], flush=True)
    print(*changes, sep="\n", end="\n" if changes else "", flush=True)
    return True


def _rows(db: sqlite3.Connection) -> list[set[tuple[object, ...]]]:
    return [
        set(db.execute(f"SELECT * FROM {table}"))
        for table in ("entities", "names", "codes", "relations")
    ]


def read_names(db: sqlite3.Connection) -> set[NameKey]:
    """Return every name in a database."""
    return set(db.execute("SELECT entity_id, lang, value FROM names"))


def name_changes(
    before: Collection[NameKey], after: Collection[NameKey]
) -> Iterator[str]:
    """Write the names gained and lost, with one line for each record."""
    gained, lost = set(after) - set(before), set(before) - set(after)
    if not gained and not lost:
        return
    yield f"  names added: {len(gained)}, removed: {len(lost)}"
    changed: defaultdict[str, tuple[list[str], list[str]]] = defaultdict(
        lambda: ([], [])
    )
    for column, names in enumerate((gained, lost)):
        for entity_id, lang, value in sorted(names):
            changed[entity_id][column].append(f"{lang} {value!r}".strip())
    for entity_id in sorted(changed)[:_RECORDS_SHOWN]:
        parts = [
            f"{verb} {_shortened(names)}"
            for verb, names in zip(
                ("added", "removed"), changed[entity_id], strict=True
            )
            if names
        ]
        yield f"  {entity_id}: {'; '.join(parts)}"
    if len(changed) > _RECORDS_SHOWN:
        yield f"  and {len(changed) - _RECORDS_SHOWN} more records"


def _shortened(names: list[str]) -> str:
    more = len(names) - _NAMES_SHOWN
    text = ", ".join(names[:_NAMES_SHOWN])
    return f"{text} and {more} more" if more > 0 else text
