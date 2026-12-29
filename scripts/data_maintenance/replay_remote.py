"""Rebuild the six December 2026 remote packs from verified October assets."""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.request import urlopen

from resolvekit.builder.sqlite import (
    SCHEMA_SQL,
    copy_subset_to_datapack,
    rebuild_fts,
)
from resolvekit.builder.utils import sha256_file

from .reconcile_inventory import SNAPSHOT, apply
from .repair_candidate import SNAPSHOTS, repair_labels

DATA = Path(__file__).resolve().parents[2] / "src" / "resolvekit" / "_data"
# The published packs index entity IDs in full-text search. Replay compares
# bytes, so it must create that layout.
PUBLISHED_SCHEMA = SCHEMA_SQL.replace("entity_id UNINDEXED,", "entity_id,")
# SHA-256 of the sorted, newline-joined entity IDs in the bundled databases that
# inventory-2026-12.json.gz has as owners. The replay reads nothing else from them.
IDS_SHA256 = {
    "geo.countries": "9298dec7fbbb86345830df1d4a5d128b0e6885bd702e3cbec0bf6cebbbf7275b",
    "geo.continental_unions": (
        "d78cfc98a4fcf6724ace4a0651adb7f1dae06c3baa40d3356707b84a01717825"
    ),
}


def verified_hash(database: Path, module: str) -> str:
    """Return the file hash of a database that holds the reviewed IDs of *module*.

    Codes, names and relations may change without affecting the remote packs.
    A changed ID could orphan or duplicate their records.
    """
    uri = f"{database.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        ids = sorted(key for (key,) in db.execute("SELECT entity_id FROM entities"))
    if hashlib.sha256("\n".join(ids).encode()).hexdigest() != IDS_SHA256[module]:
        raise ValueError(f"The IDs of {module} differ from the reviewed inventory")
    return sha256_file(database)


def replay(destination: Path, inputs: Path | None = None) -> None:
    """Populate a new cache, installing only byte-identical verified outputs."""
    assets = json.loads((SNAPSHOTS / "remote-2026-10.json").read_bytes())
    with gzip.open(SNAPSHOT, "rt", encoding="utf-8") as file:
        plan = json.load(file)
    owners = {
        module: verified_hash(
            DATA.joinpath(*module.split("."), "entities.sqlite"), module
        )
        for module in IDS_SHA256
    }
    for field in ("base", "modules"):
        plan[field] = {key: plan[field][key] for key in assets}
    with gzip.open(
        SNAPSHOTS / "admin-names-2026-12.csv.gz", "rt", encoding="utf-8"
    ) as file:
        labels = list(csv.DictReader(file))

    destination.parent.mkdir(exist_ok=True, parents=True)
    if destination.exists():
        raise FileExistsError(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp)
        result = stage / "cache"
        result.mkdir()
        for module, asset in assets.items():
            name = module.split(".")[1]
            print(f"Preparing {module}", flush=True)
            folder = stage / "geo" / name
            folder.mkdir(parents=True)
            shutil.copyfile(
                DATA / "geo" / name / "metadata.json", folder / "metadata.json"
            )
            filename = f"geo-{name}-entities.sqlite.gz"
            if inputs is None:
                source = stage / filename
                with (
                    urlopen(asset["url"], timeout=120) as response,
                    source.open("wb") as stream,
                ):
                    shutil.copyfileobj(response, stream)
            else:
                source = inputs / filename
            if sha256_file(source) != asset["gz_sha256"]:
                raise ValueError(f"Bad compressed input for {module}")
            target = folder / "entities.sqlite"
            raw = target if name != "admin1" else stage / "previous-admin1.sqlite"
            with gzip.open(source, "rb") as compressed, raw.open("wb") as stream:
                shutil.copyfileobj(compressed, stream)
            if sha256_file(raw) != asset["sha256"]:
                raise ValueError(f"Bad input for {module}")
            if name == "admin1":
                with closing(sqlite3.connect(raw)) as db:
                    ids = {
                        k
                        for (k,) in db.execute(
                            "SELECT entity_id FROM entities WHERE entity_id NOT LIKE 'country/%'"
                        )
                    }
                copy_subset_to_datapack(raw, target, ids, schema_sql=PUBLISHED_SCHEMA)
            elif name != "cities":
                with closing(sqlite3.connect(target)) as db, db:
                    repair_labels(
                        db, [r for r in labels if "admin" + r["level"] == name]
                    )
                rebuild_fts(target)
        # Country, territory and union ancestors are bundled. The inventory needs
        # them as owners. They are not exported to the remote cache.
        plan["base"] |= owners
        for module in owners:
            parts = module.split(".")
            shutil.copytree(DATA.joinpath(*parts), stage.joinpath(*parts))
        subset = stage / "remote.json.gz"
        with gzip.open(subset, "wt", encoding="utf-8") as stream:
            json.dump(plan, stream)
        apply(stage, subset)
        for module in assets:
            folder = stage.joinpath(*module.split("."))
            meta = DATA.joinpath(*module.split("."), "metadata.json")
            published = json.loads(meta.read_bytes())
            for kind, filename in {
                "sqlite": published["store_file"],
                **published["artifacts"],
            }.items():
                if (
                    sha256_file(folder / filename)
                    != published["remote_artifacts"][kind]["sha256"]
                ):
                    raise ValueError(f"Candidate hash mismatch for {module} {kind}")
            shutil.copyfile(meta, folder / "metadata.json")
            folder.rename(result / module)
        result.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument(
        "--inputs", type=Path, help="Local directory of October gzip files"
    )
    args = parser.parse_args()
    replay(args.destination, args.inputs)
