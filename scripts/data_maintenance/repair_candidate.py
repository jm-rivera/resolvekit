"""Apply the December 2026 reconciliation to a disposable, staged pack tree."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from resolvekit.core.datapack import DataPackMetadata
from resolvekit.core.util.normalization import TextNormalizer

SNAPSHOTS = Path(__file__).with_name("snapshots")
# Only the old search keys. The corrected French spelling stays in the pack.
ALIASES = {
    "country/CCK": [("Keeling Islands", "en")],
    "country/FRO": [("Foroyar", "en"), ("Færøerne", "da"), ("Føroyar", "fo")],
    "country/GRL": [("Kalaallit Nunaat", "kl")],
    "country/GUM": [("US-GU", "en")],
    "org/oecd:agency:CAN:10": [("Immigration, Refugés et Citoyenneté Canada", "fr")],
}


def repair_labels(db: sqlite3.Connection, rows: list[dict[str, str]]) -> None:
    """Change only placeholders, with an exact tier and parent-set match."""
    norm = TextNormalizer()
    for row in rows:
        key, name, lang = row["entity_id"], row["name"], row["lang"]
        parents = sorted(
            t
            for (t,) in db.execute(
                "SELECT target_id FROM relations WHERE entity_id=? AND relation_type='contained_in'",
                (key,),
            )
        )
        if "|".join(parents) != row["parents"]:
            raise ValueError(f"Parent changed for {key}")
        normalized = norm.normalize(name)
        if (
            not normalized
            or not lang
            or not row["source"]
            or name == key
            or name.startswith("?")
            or not any(c.isalpha() for c in name)
        ):
            raise ValueError(f"Invalid label for {key}")
        changed = db.execute(
            """UPDATE entities SET canonical_name=?,canonical_name_norm=?
               WHERE entity_id=? AND canonical_name=entity_id AND entity_type=?""",
            (name, normalized, key, "geo.admin" + row["level"]),
        )
        if changed.rowcount != 1:
            raise ValueError(f"Expected an unchanged placeholder for {key}")
        changed = db.execute(
            """UPDATE names SET value=?,value_norm=?,lang=?
               WHERE entity_id=? AND name_kind='canonical' AND value=entity_id""",
            (name, normalized, lang, key),
        )
        if changed.rowcount != 1:
            raise ValueError(f"Expected a single canonical row for {key}")
    if db.execute(
        "SELECT 1 FROM entities WHERE canonical_name=entity_id LIMIT 1"
    ).fetchone():
        raise ValueError("Unaccounted placeholders")


def scores(root: Path) -> dict[str, dict[str, float]]:
    """Reconstruct the shared country/region graph before normalizing each tier."""
    from resolvekit.builder.sources.datacommons.geo.prominence import (
        compute_containment_prominence,
        compute_prominence,
    )
    from scripts.build.enrich_prominence import _load_region_members

    inputs = json.loads((SNAPSHOTS / "sitelinks-2026-12.json").read_bytes())
    country = compute_prominence(
        sitelinks={key: count for key, (_, count) in inputs.items()}, populations={}
    )
    with closing(sqlite3.connect(":memory:")) as graph:
        graph.executescript("""
            CREATE TABLE entities(entity_id PRIMARY KEY, entity_type);
            CREATE TABLE relations(entity_id, relation_type, target_id);
        """)
        tiers = {}
        for module in ("countries", "regions"):
            path = root / "geo" / module / "entities.sqlite"
            with closing(
                sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as db:
                entities = dict(
                    db.execute("SELECT entity_id,entity_type FROM entities")
                )
                if module == "regions":
                    tiers = entities
                elif entities.keys() != country.keys():
                    raise ValueError("Sitelink snapshot does not match country IDs")
                if module == "countries":
                    qids = dict(
                        db.execute(
                            "SELECT entity_id,value FROM codes WHERE system='wikidata'"
                        )
                    )
                    # Two missing codes and the current redirect for Antarctic Treaty area.
                    qids.setdefault("country/ALA", "Q5689")
                    qids.setdefault("country/PRI", "Q1183")
                    if qids.get("country/ATA") == "Q21590062":
                        qids["country/ATA"] = "Q10372207"
                    for key, (qid, count) in inputs.items():
                        if (
                            qids.get(key) != qid
                            or not isinstance(count, int)
                            or count < 0
                        ):
                            raise ValueError(f"Invalid sitelink input for {key}")
                graph.executemany("INSERT INTO entities VALUES (?,?)", entities.items())
                graph.executemany(
                    "INSERT INTO relations VALUES (?,?,?)",
                    db.execute(
                        "SELECT entity_id,relation_type,target_id FROM relations"
                    ),
                )
        members = _load_region_members(graph, region_types=tiers)
    regions = compute_containment_prominence(
        region_members={k: sorted(set(v)) for k, v in members.items()},
        country_prominence=country,
        region_types=tiers,
    )
    if regions.keys() != tiers.keys():
        raise ValueError("Incomplete region scores")
    return {"countries": country, "regions": regions}


def restore_search(db: sqlite3.Connection, module: str) -> None:
    prefix = "country/" if module == "countries" else "org/"
    for key, labels in ALIASES.items():
        if not key.startswith(prefix):
            continue
        for label, lang in labels:
            db.execute(
                "INSERT INTO names VALUES (?, 'alias', ?, ?, ?, '', 0)",
                (key, label, TextNormalizer().normalize(label), lang),
            )
    if module == "countries":
        db.execute(
            "INSERT INTO codes VALUES ('country/GUM','iso3166_2','US-GU','us-gu')"
        )


def apply(root: Path) -> None:
    # Full builds require the calibration extra. Label replay does not.
    from resolvekit.builder.sqlite import (
        build_symspell_dictionary,
        rebuild_fts,
        validate_domain_db,
    )
    from resolvekit.builder.utils import sha256_file

    with gzip.open(
        SNAPSHOTS / "admin-names-2026-12.csv.gz", "rt", encoding="utf-8"
    ) as f:
        labels = list(csv.DictReader(f))
    rankings = scores(root)
    modules = [
        "geo/countries",
        "geo/regions",
        "org/governments",
        *(f"geo/admin{i}" for i in range(2, 6)),
    ]
    for module in modules:
        folder = root / module
        p = folder / "entities.sqlite"
        meta = DataPackMetadata.from_file(folder / "metadata.json")
        expected = (
            meta.remote_artifacts["sqlite"].sha256
            if meta.remote_artifacts
            else (meta.checksums or {}).get("sqlite")
        )
        if sha256_file(p) != expected or meta.module_id != module.replace("/", "."):
            raise ValueError(f"Stale input for {module}")
    for module in modules:
        folder = root / module
        p = folder / "entities.sqlite"
        meta = DataPackMetadata.from_file(folder / "metadata.json")
        sources = list(meta.source_datasets)
        with closing(sqlite3.connect(p)) as db, db:
            if folder.name.startswith("admin"):
                subset = [r for r in labels if "admin" + r["level"] == folder.name]
                repair_labels(db, subset)
                sources.append("wikidata")
                if any(r["source"] == "Eurostat GEO" for r in subset):
                    sources.append("eurostat_geo")
            if folder.name in rankings:
                sources.append("wikidata")
                for key, value in rankings[folder.name].items():
                    db.execute(
                        """UPDATE entities SET attrs_json=json_set(coalesce(attrs_json,'{}'),'$.prominence',?)
                           WHERE entity_id=?""",
                        (value, key),
                    )
            if folder.name in ("countries", "governments"):
                restore_search(db, folder.name)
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
                "build_timestamp": datetime.now(UTC).isoformat(),
                "source_datasets": list(dict.fromkeys(sources)),
                "checksums": checksums,
                "quality_metrics": metrics,
                "distribution": "bundled",
                "remote_artifacts": None,
            }
        ).to_file(folder / "metadata.json")
        print(module, checksums["sqlite"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging_root", type=Path)
    apply(parser.parse_args().staging_root)
