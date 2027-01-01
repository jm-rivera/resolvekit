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

from resolvekit._core.datapack import DataPackMetadata
from resolvekit._core.linking.retired import replacement_of, retired_ids
from resolvekit._core.store.name_index import WHOLE_NAME
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE
from resolvekit.builder.area_links import areas_above
from resolvekit.builder.name_files import NAMES_FILE, write_name_file
from resolvekit.builder.sources.datacommons.geo.prominence import (
    compute_place_prominence,
)
from resolvekit.builder.sqlite import (
    SCHEMA_SQL,
    copy_subset_to_datapack,
    rebuild_fts,
)
from resolvekit.builder.utils import sha256_file

from .area_changes import (
    add_areas,
    add_codes,
    change_links,
    correct_labels,
    merge_retired,
    rename_subdivision_codes,
    store_countries,
)
from .reconcile_inventory import SNAPSHOT, apply
from .repair_candidate import SNAPSHOTS, repair_labels

DATA = Path(__file__).resolve().parents[2] / "src" / "resolvekit" / "_data"
# The published packs index entity IDs in full-text search. Replay compares
# bytes, so it must create that layout.
PUBLISHED_SCHEMA = SCHEMA_SQL.replace("entity_id UNINDEXED,", "entity_id,")
# SHA-256 of the sorted, newline-joined entity IDs in the bundled databases that
# inventory-2026-12.json.gz has as owners. The replay reads nothing else from them.
IDS_SHA256 = {
    "geo.countries": "80f6e4973158431b154aa17c87b7bacdebec412c736c6cd212da6d2f1ebc1103",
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


def place_signals() -> tuple[dict[str, int], dict[str, float]]:
    """Return the sitelinks and the populations of the rank snapshot."""
    populations: dict[str, float] = {}
    sitelinks: dict[str, int] = {}
    with gzip.open(
        SNAPSHOTS / "place-ranks-2026-12.csv.gz", "rt", encoding="utf-8"
    ) as file:
        for row in csv.DictReader(file):
            if row["sitelinks"]:
                sitelinks[row["entity_id"]] = int(row["sitelinks"])
            else:
                populations[row["entity_id"]] = float(row["population"])
    for old, row in retired_ids().items():
        if row.module and old in sitelinks:
            new = row.replacement
            sitelinks[new] = max(sitelinks[old], sitelinks.get(new, 0))
    return sitelinks, populations


def snapshot_rows(name: str) -> list[dict[str, str]]:
    """Return the rows of a compressed CSV file in the folder of snapshots.

    A row of a retired area is one of the area that replaced it.
    """
    with gzip.open(SNAPSHOTS / name, "rt", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    for row in rows:
        for column in row.keys() & {"entity_id", "parent"}:
            row[column] = replacement_of(row[column]) or row[column]
    return rows


def add_names(database: Path, rows: list[dict[str, str]]) -> None:
    """Add those of *rows* whose place is in *database*.

    A name with a comma matches only as a whole: "Roswell, Mexico" is a part of
    "Roswell, New Mexico".
    """
    normalize = TextNormalizer(GEO_NORMALIZATION_PROFILE).normalize
    with closing(sqlite3.connect(database)) as db, db:
        ids = {key for (key,) in db.execute("SELECT entity_id FROM entities")}
        db.executemany(
            "INSERT OR IGNORE INTO names VALUES (?, ?, ?, ?, ?, '', 0)",
            [
                (
                    row["entity_id"],
                    WHOLE_NAME if "," in row["name"] else "alias",
                    row["name"],
                    normalize(row["name"]),
                    row["lang"],
                )
                for row in rows
                if row["entity_id"] in ids
            ],
        )


def city_areas() -> list[str]:
    """Return the IDs of the administrative areas that are also cities."""
    found: list[str] = []
    for name in ("city-areas-2026-12.txt.gz", "geonames-city-areas-2027-01.txt.gz"):
        with gzip.open(SNAPSHOTS / name, "rt", encoding="utf-8") as file:
            found += file.read().splitlines()
    return list(dict.fromkeys(replacement_of(key) or key for key in found))


def add_towns(cities: Path, rows: list[dict[str, str]]) -> None:
    """Add the GeoNames towns *rows* to *cities*, with the area that each is in."""
    normalize = TextNormalizer(GEO_NORMALIZATION_PROFILE).normalize
    prominence = compute_place_prominence(
        [row["entity_id"] for row in rows],
        sitelinks={row["entity_id"]: int(row["sitelinks"]) for row in rows},
        populations={},
    )
    with closing(sqlite3.connect(cities)) as db, db:
        for row in rows:
            key, name = row["entity_id"], row["name"]
            attributes = {
                "centroid_lat": row["latitude"],
                "centroid_lon": row["longitude"],
                "prominence": prominence[key],
                "source": "geonames",
            }
            db.execute(
                "INSERT INTO entities VALUES (?, 'geo.city', ?, ?, NULL, NULL, ?)",
                (key, name, normalize(name), json.dumps(attributes)),
            )
            db.executemany(
                "INSERT OR IGNORE INTO names VALUES (?, ?, ?, ?, 'en', '', ?)",
                [
                    (key, kind, value, normalize(value), kind == "canonical")
                    for kind, value in (
                        ("canonical", name),
                        ("alias", row["ascii_name"]),
                    )
                    if value
                ],
            )
            db.execute(
                "INSERT INTO relations VALUES (?, 'contained_in', ?, NULL, NULL)",
                (key, row["parent"]),
            )
            source, _, item = key.partition("/")
            if source == "wikidataId":
                db.execute(
                    "INSERT INTO codes VALUES (?, 'wikidata', ?, ?)",
                    (key, item, item.casefold()),
                )


def copy_city_areas(cities: Path, areas: list[Path], ids: list[str]) -> None:
    """Copy the records *ids* from the packs *areas* to *cities*, as cities.

    Raises:
        ValueError: If no pack of *areas* has one of the IDs.
    """
    with closing(sqlite3.connect(cities)) as db:
        db.execute("CREATE TEMP TABLE picked (entity_id TEXT PRIMARY KEY)")
        db.executemany("INSERT INTO picked VALUES (?)", [(key,) for key in ids])
        copied = 0
        for area in areas:
            db.commit()
            db.execute("ATTACH DATABASE ? AS area", (str(area),))
            copied += db.execute(
                """INSERT INTO main.entities
                   SELECT entity_id, 'geo.city', canonical_name, canonical_name_norm,
                          valid_from, valid_until, attrs_json
                   FROM area.entities WHERE entity_id IN picked ORDER BY entity_id"""
            ).rowcount
            for table in ("names", "codes", "relations"):
                db.execute(
                    f"INSERT INTO main.{table} SELECT * FROM area.{table}"
                    " WHERE entity_id IN picked ORDER BY entity_id, rowid"
                )
            db.commit()
            db.execute("DETACH DATABASE area")
    if copied != len(ids):
        raise ValueError(f"{len(ids) - copied} city areas are in no pack")


def store_prominence(
    database: Path, *, sitelinks: dict[str, int], populations: dict[str, float]
) -> None:
    """Replace the prominence of every place in *database*."""
    with closing(sqlite3.connect(database)) as db, db:
        ids = [key for (key,) in db.execute("SELECT entity_id FROM entities")]
        prominence = compute_place_prominence(
            ids, sitelinks=sitelinks, populations=populations
        )
        db.executemany(
            """UPDATE entities
               SET attrs_json = json_set(coalesce(attrs_json, '{}'), '$.prominence', ?)
               WHERE entity_id = ?""",
            [(prominence[key], key) for key in ids],
        )


def add_coordinates(database: Path, rows: list[dict[str, str]]) -> None:
    """Store the coordinates of *rows* for the places of *database* that lack them."""
    with closing(sqlite3.connect(database)) as db, db:
        db.executemany(
            """UPDATE entities
               SET attrs_json = json_set(
                   coalesce(attrs_json, '{}'), '$.centroid_lat', ?, '$.centroid_lon', ?
               )
               WHERE entity_id = ? AND attrs_json ->> '$.centroid_lat' IS NULL""",
            [(row["latitude"], row["longitude"], row["entity_id"]) for row in rows],
        )


def link_areas(databases: list[Path]) -> None:
    """Give each database the links of the areas above its places.

    Those areas are in other packs, which may not be loaded.
    """
    places: dict[Path, list[str]] = {}
    parents: dict[str, set[str]] = {}
    for database in databases:
        with closing(sqlite3.connect(database)) as db:
            places[database] = [
                key for (key,) in db.execute("SELECT entity_id FROM entities")
            ]
            for place, parent in db.execute(
                "SELECT entity_id, target_id FROM relations"
                " WHERE relation_type = 'contained_in'"
            ):
                parents.setdefault(place, set()).add(parent)
    for database in databases:
        with closing(sqlite3.connect(database)) as db, db:
            db.executemany(
                "INSERT INTO relations VALUES (?, 'contained_in', ?, NULL, NULL)",
                [
                    (area, parent)
                    for area in sorted(areas_above(places[database], parents=parents))
                    for parent in sorted(parents[area])
                ],
            )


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
    labels = snapshot_rows("admin-names-2026-12.csv.gz")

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
            metadata = DataPackMetadata.from_file(DATA / "geo" / name / "metadata.json")
            # Their index is built last, from the finished databases.
            metadata.model_copy(
                update={
                    "distribution": "bundled",
                    "artifacts": None,
                    "remote_artifacts": None,
                }
            ).to_file(folder / "metadata.json")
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
        databases = [stage.joinpath(*m.split("."), "entities.sqlite") for m in assets]
        admin1 = stage / "geo" / "admin1" / "entities.sqlite"
        changes = json.loads(
            (SNAPSHOTS / "first-level-areas-2027-01.json").read_bytes()
        )
        for database in databases:
            rename_subdivision_codes(database)
            correct_labels(database, changes["names"])
        add_areas(admin1, changes["areas"])
        with closing(sqlite3.connect(admin1)) as db, db:
            add_codes(
                db, {(k, "iso3166_2"): v for k, v in changes["iso3166_2"].items()}
            )
        merge_retired(databases)
        sitelinks, populations = place_signals()
        sitelinks |= {row["entity_id"]: row["sitelinks"] for row in changes["areas"]}
        names = [
            *snapshot_rows("place-names-2026-12.csv.gz"),
            *snapshot_rows("geonames-names-2027-01.csv.gz"),
        ]
        coordinates = snapshot_rows("place-coordinates-2027-01.csv.gz")
        for database in databases:
            store_prominence(database, sitelinks=sitelinks, populations=populations)
            add_names(database, names)
            add_coordinates(database, coordinates)
        copy_city_areas(
            stage / "geo" / "cities" / "entities.sqlite",
            [stage / "geo" / f"admin{n}" / "entities.sqlite" for n in range(1, 6)],
            city_areas(),
        )
        add_towns(
            stage / "geo" / "cities" / "entities.sqlite",
            snapshot_rows("geonames-towns-2027-01.csv.gz"),
        )
        countries = stage / "geo" / "countries" / "entities.sqlite"
        with (SNAPSHOTS / "area-links-2027-01.csv").open(encoding="utf-8") as file:
            change_links([*databases, countries], list(csv.DictReader(file)))
        link_areas(databases)
        store_countries(databases, countries)
        for database in databases:
            rebuild_fts(database)
        bundled = [
            DATA / "geo" / name / "entities.sqlite" for name in ("countries", "regions")
        ]
        for database in databases:
            others = [other for other in databases if other != database]
            write_name_file(
                database, database.parent / NAMES_FILE, beside=[*others, *bundled]
            )
        for module, database in zip(assets, databases, strict=True):
            folder = database.parent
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
