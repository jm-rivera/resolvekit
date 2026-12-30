"""Replay the source-checked December inventory changes on a disposable staging tree."""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from resolvekit._core.datapack import DataPackMetadata
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE
from resolvekit._packs.org.pack import ORG_NORMALIZATION_PROFILE

SNAPSHOT = Path(__file__).with_name("snapshots") / "inventory-2026-12.json.gz"


def validate_plan(
    modules: dict[str, list[dict[str, Any]]], owners: dict[str, str]
) -> None:
    """Check all owners and parent levels before changing any database."""
    planned = dict(owners)
    elstat_codes = {
        row["id"]: row["codes"]["elstat"]
        for changes in modules.values()
        for row in changes
        if "elstat" in row.get("codes", {})
    }
    for module, changes in modules.items():
        for row in changes:
            key = row["id"]
            if (
                not row.get("source", "").strip()
                or not row.get("reference", "").strip()
            ):
                raise ValueError(f"Missing evidence for {key}")
            if row["op"] in {"add", "org", "label"} and (
                not row["lang"].strip() or not row["name"].strip() or row["name"] == key
            ):
                raise ValueError(f"Invalid label for {key}")
            if row["op"] == "coordinates" and (
                module != "geo.cities"
                or not -90 <= float(row["lat"]) <= 90
                or not -180 <= float(row["lon"]) <= 180
            ):
                raise ValueError(f"Invalid coordinates for {key}")
            if row["op"] in {"add", "org"}:
                if row["op"] == "org" and (module, row["entity_type"]) not in {
                    ("org.lenders", "org.lending_entity"),
                    ("org.political_parties", "org.political_party"),
                }:
                    raise ValueError(f"Unknown organization type for {key}")
                if (
                    key in planned
                    or not key
                    or (
                        row["op"] == "add"
                        and (
                            not re.fullmatch(r"wikidataId/Q[1-9][0-9]*", key)
                            or row.get("entity_type", module) != module
                            or not re.fullmatch(r"geo[.]admin[2-5]", module)
                        )
                    )
                ):
                    raise ValueError(f"Duplicate or invalid new ID {key}")
                planned[key] = module
            elif owners.get(key) != module or row["op"] not in {
                "label",
                "extend",
                "link",
                "ancestor",
                "add_parent",
                "drop_self",
                "drop_parent",
                "recoded",
                "coordinates",
            }:
                raise ValueError(f"Unexpected operation or owner for {key}")
    for module, changes in modules.items():
        for row in changes:
            if row["op"] in {"ancestor", "drop_self", "drop_parent"}:
                key = row["id"]
                if not re.fullmatch(r"geo[.]admin[1-5]", module):
                    raise ValueError(f"Invalid administrative owner for {key}")
                if row["op"] in {"drop_self", "drop_parent"}:
                    dropped = {key, row.get("parent", key)}
                    if not row["retained"] or any(
                        p in dropped or p not in owners for p in row["retained"]
                    ):
                        raise ValueError(f"Missing retained parent for {key}")
                    continue
                path = row["path"]
                parent = row["parent"]
                target = owners.get(parent, "")
                if (
                    len(path) < 2
                    or path[0] != key
                    or path[-1] != parent
                    or len(set(path)) != len(path)
                    or owners.get(row["country"]) != "geo.countries"
                    or not (
                        (target == "geo.countries" and parent == row["country"])
                        or (
                            re.fullmatch(r"geo[.]admin[1-5]", target)
                            and target < module
                        )
                    )
                ):
                    raise ValueError(f"Invalid ancestor path for {key}")
                continue
            if row["op"] == "add_parent":
                if (
                    not re.fullmatch(r"geo[.](admin[1-5]|cities)", module)
                    or owners.get(row["parent"])
                    not in {"geo.countries", "geo.continental_unions"}
                    or not row["parents"]
                    or row["parent"] in row["parents"]
                ):
                    raise ValueError(f"Invalid additional parent for {row['id']}")
                continue
            if row["op"] not in {"add", "link"}:
                continue
            parent = row["parent"]
            # Greek regional units and municipalities share a legacy pack.
            # ELSTAT's hierarchy has stable parent codes across skipped tiers.
            parent_module = planned.get(parent)
            greek = row["source"] == "elstat_2026"
            if greek:
                code = row["codes"]["elstat"]
                parent_code = row["attrs"]["elstat_parent"]
                allowed = {
                    ("geo.admin2", "geo.admin2"),
                    ("geo.admin4", "geo.admin2"),
                    ("geo.admin4", "geo.admin3"),
                    ("geo.admin5", "geo.admin3"),
                    ("geo.admin5", "geo.admin4"),
                }
                if (
                    (module, parent_module) not in allowed
                    or elstat_codes.get(parent, parent_code) != parent_code
                    or len(code) != len(parent_code) + 2
                    or not code.startswith(parent_code)
                    or (module == parent_module and parent not in owners)
                ):
                    raise ValueError(f"Invalid ELSTAT hierarchy for {row['id']}")
            elif module == "geo.cities":
                if parent_module != "geo.admin3" or row["op"] != "link":
                    raise ValueError(f"Invalid city link for {row['id']}")
            elif (row["source"], module) in {
                ("ocha_cod_civ", "geo.admin4"),
                ("cvuc_cameroon", "geo.admin5"),
            }:
                if (
                    parent_module != "geo.admin2"
                    or not row["attrs"]["source_parent_code"]
                ):
                    raise ValueError(f"Missing department for {row['id']}")
            elif (
                not module.startswith("geo.admin")
                or parent_module != f"geo.admin{int(module[-1]) - 1}"
            ):
                raise ValueError(
                    f"Missing or wrong-level parent {parent} for {row['id']}"
                )


def change(
    db: sqlite3.Connection, module: str, row: dict[str, Any], norm: TextNormalizer
) -> None:
    key, op = row["id"], row["op"]
    codes = dict(row.get("codes", {}))
    if op == "coordinates":
        attrs = json.loads(
            db.execute(
                "SELECT attrs_json FROM entities WHERE entity_id=?", (key,)
            ).fetchone()[0]
        )
        if "centroid_lat" in attrs or "centroid_lon" in attrs:
            raise ValueError(f"Existing coordinates for {key}")
        attrs.update(centroid_lat=row["lat"], centroid_lon=row["lon"])
        db.execute(
            "UPDATE entities SET attrs_json=? WHERE entity_id=?",
            (
                json.dumps(attrs, sort_keys=True, ensure_ascii=False, allow_nan=False),
                key,
            ),
        )
    if op == "recoded":
        old = row["old"]
        name = (
            old.replace(chr(92) + '"', '"')
            if module == "geo.cities"
            else old.encode("latin-1").decode("utf-8")
        )
        if name != row["name"]:
            raise ValueError(f"Not an encoding repair: {key}")
        ent = db.execute(
            "UPDATE entities SET canonical_name=?,canonical_name_norm=? WHERE entity_id=? AND canonical_name=?",
            (name, norm.normalize(name), key, old),
        )
        legacy = db.execute(
            "UPDATE names SET name_kind='alias',is_preferred=0 WHERE entity_id=? AND name_kind='canonical' AND value=?",
            (key, old),
        )
        if ent.rowcount != 1 or legacy.rowcount != 1:
            raise ValueError(f"Stale label for {key}")
        db.execute(
            "INSERT INTO names VALUES(?,'canonical',?,?,'en','',1)",
            (key, name, norm.normalize(name)),
        )
    if op in {"add", "label", "org"}:
        name, lang = row["name"], row["lang"]
        if (
            not lang
            or not name.strip()
            or name == key
            or name.startswith("?")
            or not any(c.isalpha() for c in name)
        ):
            raise ValueError(f"Invalid label for {key}")
        normalized = norm.normalize(name)
        if op == "label":
            parents = sorted(
                t
                for (t,) in db.execute(
                    "SELECT target_id FROM relations WHERE entity_id=? AND relation_type='contained_in'",
                    (key,),
                )
            )
            if row["parents"] != parents:
                raise ValueError(f"Changed parents for {key}")
            ent = db.execute(
                "UPDATE entities SET canonical_name=?,canonical_name_norm=? WHERE entity_id=? AND canonical_name=entity_id",
                (name, normalized, key),
            )
            label = db.execute(
                "UPDATE names SET value=?, value_norm=?, lang=? WHERE entity_id=? AND name_kind='canonical' AND value=entity_id",
                (name, normalized, lang, key),
            )
            if ent.rowcount != 1 or label.rowcount != 1:
                raise ValueError(f"Expected a single placeholder for {key}")
        else:
            attrs = dict(
                row.get("attrs", {}),
                source=row["source"],
                source_reference=row["reference"],
            )
            if op == "add":
                attrs["admin_level"] = int(module[-1])
            db.execute(
                "INSERT INTO entities VALUES(?,?,?,?,NULL,NULL,?)",
                (
                    key,
                    row.get("entity_type", module),
                    name,
                    normalized,
                    json.dumps(
                        attrs, sort_keys=True, ensure_ascii=False, allow_nan=False
                    ),
                ),
            )
            db.execute(
                "INSERT INTO names VALUES(?,'canonical',?,?,?,'',1)",
                (key, name, normalized, lang),
            )
            if op == "add":
                codes.update(dcid=key, wikidata=key.split("/")[1])
    if op in {"drop_self", "drop_parent"}:
        # Only an undated edge can be removed: the reflexive one, or the one to the
        # named parent. Require the exact reviewed set of other parents to survive.
        deleted = db.execute(
            "DELETE FROM relations WHERE entity_id=? AND relation_type='contained_in' "
            "AND target_id=? AND valid_from IS NULL AND valid_until IS NULL",
            (key, key if op == "drop_self" else row["parent"]),
        )
        retained = sorted(
            t
            for (t,) in db.execute(
                "SELECT target_id FROM relations WHERE entity_id=? AND relation_type='contained_in'",
                (key,),
            )
        )
        if deleted.rowcount != 1 or not retained or retained != row["retained"]:
            raise ValueError(f"Unexpected parents to drop for {key}")
    if op in {"add", "link", "ancestor", "add_parent"}:
        parents = sorted(
            t
            for (t,) in db.execute(
                "SELECT target_id FROM relations WHERE entity_id=? AND relation_type='contained_in'",
                (key,),
            )
        )
        # Only add_parent names existing parents. The other operations need none.
        if parents != row.get("parents", []):
            raise ValueError(f"Unexpected parents for {key}")
        db.execute(
            "INSERT INTO relations VALUES(?,'contained_in',?,NULL,NULL)",
            (key, row["parent"]),
        )
    for label, language in row.get("aliases", []):
        lookup = norm.normalize(label)
        if not lookup or not language:
            raise ValueError(f"Bad alias for {key}")
        if not db.execute(
            "SELECT 1 FROM names WHERE entity_id=? AND value_norm=? AND lang=?",
            (key, lookup, language),
        ).fetchone():
            db.execute(
                "INSERT INTO names VALUES(?,'alias',?,?,?,'',0)",
                (key, label, lookup, language),
            )
    for system, value in sorted(codes.items()):
        if (
            not value.strip()
            or db.execute(
                "SELECT 1 FROM codes WHERE system=? AND value_norm=?",
                (system, value.casefold()),
            ).fetchone()
        ):
            raise ValueError(f"Duplicate or empty {system} code for {key}")
        db.execute(
            "INSERT INTO codes VALUES(?,?,?,?)", (key, system, value, value.casefold())
        )


def apply(root: Path, snapshot: Path = SNAPSHOT) -> None:
    from resolvekit.builder.sqlite import (
        build_symspell_dictionary,
        rebuild_fts,
        validate_domain_db,
    )
    from resolvekit.builder.utils import sha256_file

    with gzip.open(snapshot, "rt", encoding="utf-8") as file:
        plan = json.load(file)
    if not plan["modules"].keys() <= plan["base"].keys():
        raise ValueError("Missing baseline for modified module")
    owners: dict[str, str] = {}
    for module, expected in plan["base"].items():
        folder = root.joinpath(*module.split("."))
        db_path = folder / "entities.sqlite"
        if (
            not db_path.is_file()
            or sha256_file(db_path) != expected
            or DataPackMetadata.from_file(folder / "metadata.json").module_id != module
        ):
            raise ValueError(f"Stale input for {module}")
        with closing(sqlite3.connect(db_path)) as db:
            for (key,) in db.execute("SELECT entity_id FROM entities"):
                if key in owners:
                    raise ValueError(f"Duplicate input owner for {key}")
                owners[key] = module
    validate_plan(plan["modules"], owners)
    for module, changes in plan["modules"].items():
        folder = root.joinpath(*module.split("."))
        p = folder / "entities.sqlite"
        meta = DataPackMetadata.from_file(folder / "metadata.json")
        norm = TextNormalizer(
            ORG_NORMALIZATION_PROFILE
            if module.startswith("org.")
            else GEO_NORMALIZATION_PROFILE
        )
        with closing(sqlite3.connect(p)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            for row in changes:
                change(db, module, row, norm)
            if (
                module.startswith("geo.")
                and db.execute(
                    "SELECT 1 FROM entities WHERE entity_id=canonical_name LIMIT 1"
                ).fetchone()
            ):
                raise ValueError(f"Unresolved placeholders in {module}")
        rebuild_fts(p)
        metrics, errors = validate_domain_db(p, allow_external_relation_targets=True)
        if errors:
            raise ValueError(errors)
        build_symspell_dictionary(p, folder / "symspell.dict")
        checksums = {
            k: sha256_file(folder / v)
            for k, v in {"sqlite": p.name, **(meta.artifacts or {})}.items()
        }
        meta.model_copy(
            update={
                "build_timestamp": plan["retrieved"],
                "quality_metrics": metrics,
                "checksums": checksums,
                "source_datasets": sorted(
                    set(meta.source_datasets) | {r["source"] for r in changes}
                ),
                "distribution": "bundled",
                "remote_artifacts": None,
            }
        ).to_file(folder / "metadata.json")
        print(module, len(changes), checksums["sqlite"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging_root", type=Path)
    apply(parser.parse_args().staging_root)
