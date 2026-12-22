"""Apply the curated OECD facts and duplicate merges to the packaged datapacks.

Adds the rows that ``builder/oecd_curation.py`` computes from
``oecd_curation.yaml`` and ``same_as.json`` (provider codes, former names, the
OPIC succession, recipient wordings, the recipient codes of continents, and the
names and codes of duplicate organization records), and the formal names of the
Democratic Republic of the Congo from ``formal_names.yaml``. Packs with nothing to add stay untouched, so a
second run changes nothing. Run ``scripts.release.sync_manifest`` afterwards.
"""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from resolvekit.builder.formal_names import build_formal_name_contribution
from resolvekit.builder.oecd_curation import (
    build_oecd_curation_contribution,
    rows_for,
)
from resolvekit.builder.pipeline.contribution import (
    GraphContribution,
    apply_contribution,
)
from scripts.data_maintenance._pack_update import update_pack

# Every pack that holds OECD codes or a duplicate organization record.
MODULES = (
    "geo.continental_unions",
    "geo.continents",
    "geo.countries",
    "geo.regions",
    "org.governments",
    "org.lenders",
    "org.providers",
)
_RENAMED_COUNTRIES = frozenset({"country/COD"})


def contributions(root: Path) -> dict[str, GraphContribution]:
    """Return the builder's rows for each pack under *root*."""
    databases = {
        module: root.joinpath(*module.split("."), "entities.sqlite")
        for module in MODULES
    }
    curation = build_oecd_curation_contribution(list(databases.values()))
    rows = {module: rows_for(curation, db) for module, db in databases.items()}
    formal = build_formal_name_contribution(databases["geo.countries"])
    rows["geo.countries"].names.extend(
        name for name in formal.names if name["entity_id"] in _RENAMED_COUNTRIES
    )
    return rows


def changes(database: Path, contribution: GraphContribution) -> bool:
    """Tell whether *contribution* would alter *database*, without writing to it."""
    with closing(sqlite3.connect(":memory:")) as copy:
        with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as source:
            source.backup(copy)
        before = _content(copy)
        apply_contribution(conn=copy, contribution=contribution)
        return _content(copy) != before


def _content(db: sqlite3.Connection) -> list[set[tuple[object, ...]]]:
    return [
        set(db.execute(f"SELECT * FROM {table}"))
        for table in ("entities", "names", "codes", "relations")
    ]


def apply(root: Path) -> None:
    """Update the packs under *root* in place."""
    for module, contribution in contributions(root).items():
        folder = root.joinpath(*module.split("."))
        if changes(folder / "entities.sqlite", contribution):
            update_pack(folder, contribution)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Directory of bundled datapacks")
    apply(parser.parse_args().root)
