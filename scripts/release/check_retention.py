"""Find losses across a pair of unpacked ResolveKit releases, including tier moves.

An ID that is gone needs a row in ``_core/linking/data/retired_ids.json``, or a place in
``REMOVED_ENTITY_IDS`` of ``builder/module_catalog.py`` if it stood for no entity. With
``--bundled-ids`` this is all that the check looks at, in the modules that ship with
the package, so that it runs without a download of the other modules.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Collection, Iterator, Mapping
from contextlib import closing
from pathlib import Path

from resolvekit._core.linking.retired import RetiredId, retired_ids
from resolvekit._core.module_registry import load_module_metadata
from resolvekit._core.remote import cached_module_path
from resolvekit.builder.datapack_layout import module_pack_dir
from resolvekit.builder.module_catalog import REMOVED_ENTITY_IDS, catalog_entries
from resolvekit.builder.utils import sha256_file


def _packs(
    root: Path, cache: Path | None, *, build: bool = False, bundled_only: bool = False
) -> dict[str, Path]:
    """Use published manifest overrides or the current pre-sync build catalog."""
    overrides = {}
    if build:
        modules = [entry.module_id for entry in catalog_entries()]
    else:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        entries = manifest.get("modules") if isinstance(manifest, dict) else None
        if not isinstance(entries, list) or not all(
            isinstance(entry, dict) and isinstance(entry.get("module_id"), str)
            for entry in entries
        ):
            raise ValueError(f"Invalid manifest in {root}")
        modules = [entry["module_id"] for entry in entries]
        for entry in entries:
            overrides[entry["module_id"]] = {
                k: entry[k] for k in ("distribution", "remote_artifacts") if k in entry
            }
    packs: dict[str, Path] = {}
    for module in modules:
        if module in packs:
            raise ValueError(f"Duplicate module {module} in {root}")
        folder = module_pack_dir(module_id=module, datapacks_root=root)
        if not (folder / "metadata.json").is_file():
            # The catalog also includes unbuilt recipes, as in sync_manifest.
            # A shipped pack that is missing here shows up as removed IDs.
            if build:
                continue
            raise ValueError(f"Missing module {module} in {root}")
        meta = load_module_metadata(module, folder, overrides=overrides)
        if meta.module_id != module:
            raise ValueError(f"Incorrect metadata for {module} in {root}")
        path = folder / meta.store_file
        if meta.distribution == "remote":
            if bundled_only:
                continue
            if not meta.remote_artifacts or "sqlite" not in meta.remote_artifacts:
                raise ValueError(f"Missing remote SQLite spec for {module}")
            expected = meta.remote_artifacts["sqlite"].sha256
            if cache is not None:
                # A flat cache can hold the store without its other artifacts.
                # The digest check below still applies to it.
                found = cached_module_path(meta, cache_dir=cache) or cache / module
                if (found / meta.store_file).is_file():
                    path = found / meta.store_file
        else:
            expected = (meta.checksums or {}).get("sqlite")
        if not expected or sha256_file(path) != expected.lower():
            raise ValueError(
                f"Missing or mismatched SQLite checksum for {module} in {root}"
            )
        packs[module] = path

    if not packs:
        raise ValueError(f"No data packs in {root}")
    return packs


def _load(db: sqlite3.Connection, side: int, packs: dict[str, Path]) -> None:
    # A city that is also an administrative area is in two packs, and counts once.
    for module, path in packs.items():
        db.execute(
            "ATTACH DATABASE ? AS pack",
            (path.resolve().as_uri() + "?mode=ro&immutable=1",),
        )
        try:
            with db:
                db.execute(
                    """INSERT INTO records
                       SELECT ?, entity_id, ?, canonical_name,
                              CASE WHEN json_type(attrs_json, '$.prominence') IN ('integer','real')
                                   THEN json_extract(attrs_json, '$.prominence') END
                       FROM pack.entities WHERE true
                       ON CONFLICT DO UPDATE SET
                           name=iif(name=id, excluded.name, name),
                           score=coalesce(score, excluded.score)""",
                    (side, module),
                )
                db.execute(
                    """INSERT OR IGNORE INTO labels
                       SELECT ?, entity_id, value_norm FROM pack.names
                       WHERE ? = 1 OR value <> entity_id""",
                    (side, side),
                )
                db.execute(
                    """INSERT OR IGNORE INTO codes
                       SELECT ?, entity_id, system, value_norm FROM pack.codes
                       WHERE entity_id IN (SELECT id FROM retired
                                           UNION SELECT current FROM retired)""",
                    (side,),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Invalid entity in {module}") from exc
        finally:
            db.execute("DETACH DATABASE pack")


# Join on the stable ID across all packs so a tier move cannot hide a loss. ``now``
# has the ID that stands for each earlier record: its own, or its replacement.
_LOST_IDS = """
SELECT 'removed' AS issue, b.id, b.module, NULL AS after, b.name AS previous
FROM records b LEFT JOIN now USING (id)
WHERE b.side=0 AND now.id IS NULL
UNION ALL
SELECT 'lost_code', c.id, b.module, a.module, c.system || '=' || c.norm
FROM codes c JOIN records b ON b.side=0 AND c.id=b.id
JOIN now ON now.id=c.id AND now.current<>c.id
JOIN records a ON a.side=1 AND a.id=now.current
WHERE c.side=0 AND NOT EXISTS (
    SELECT 1 FROM codes d WHERE d.side=1 AND d.system=c.system AND d.norm=c.norm
    AND d.id IN (now.current, c.id)
)
"""
_LOST_CONTENT = """
UNION ALL
SELECT 'lost_label', b.id, b.module, a.module, b.name
FROM records b JOIN records a ON a.side=1 AND b.id=a.id
WHERE b.side=0 AND b.name<>b.id AND a.name=a.id
UNION ALL
SELECT 'lost_prominence', b.id, b.module, a.module, b.score
FROM records b JOIN records a ON a.side=1 AND b.id=a.id
WHERE b.side=0 AND b.score IS NOT NULL AND a.score IS NULL
UNION ALL
SELECT 'lost_name_key', b.id, b.module, a.module, n.norm
FROM labels n JOIN records b ON b.side=0 AND n.id=b.id
JOIN now ON now.id=n.id
JOIN records a ON a.side=1 AND a.id=now.current
WHERE n.side=0 AND NOT EXISTS (
    SELECT 1 FROM labels m WHERE m.side=1 AND m.id=now.current AND m.norm=n.norm
)
"""


def losses(
    before: dict[str, Path],
    after: dict[str, Path],
    *,
    retired: Mapping[str, RetiredId] | None = None,
    removed: Collection[str] = REMOVED_ENTITY_IDS,
    ids_only: bool = False,
) -> Iterator[dict[str, object]]:
    """Compare stable IDs on disk without loading all names into Python memory.

    Args:
        before: The packs of the earlier release, by module.
        after: The packs to check.
        retired: The replacement of each retired ID. The shipped table by default.
        removed: IDs that may be gone without a replacement.
        ids_only: Report only IDs that nothing stands for, and the codes of a retired
            record that no longer lead to its replacement.
    """
    retired = retired_ids() if retired is None else retired
    with closing(sqlite3.connect("", uri=True)) as db:
        db.executescript("""
            CREATE TABLE records(side, id TEXT, module, name, score, PRIMARY KEY(side,id)) WITHOUT ROWID;
            CREATE TABLE labels(side, id TEXT, norm TEXT, PRIMARY KEY(side,id,norm)) WITHOUT ROWID;
            CREATE TABLE codes(side, id TEXT, system TEXT, norm TEXT, PRIMARY KEY(side,id,system,norm)) WITHOUT ROWID;
            CREATE TABLE retired(id TEXT PRIMARY KEY, current TEXT) WITHOUT ROWID;
        """)
        db.executemany(
            "INSERT INTO retired VALUES (?, ?)",
            ((old, row.replacement) for old, row in retired.items()),
        )
        # The table answers for the codes that its rows hold.
        db.executemany(
            "INSERT INTO codes VALUES (1, ?, ?, ?)",
            (
                (old, system, value.lower())
                for old, row in retired.items()
                for system, value in row.codes.items()
            ),
        )
        _load(db, 0, before)
        _load(db, 1, after)
        db.execute("""
            CREATE TEMP TABLE now AS
            SELECT b.id, a.id AS current FROM records b
            LEFT JOIN records own ON own.side=1 AND own.id=b.id
            LEFT JOIN retired r ON r.id=b.id
            JOIN records a ON a.side=1 AND a.id=coalesce(own.id, r.current)
            WHERE b.side=0
        """)
        db.execute("CREATE INDEX temp.now_id ON now(id)")
        query = _LOST_IDS if ids_only else _LOST_IDS + _LOST_CONTENT
        for issue, eid, old, new, previous in db.execute(query + "ORDER BY 1, 2, 5"):
            if issue == "removed" and eid in removed:
                continue
            yield {
                "issue": issue,
                "entity_id": eid,
                "before": old,
                "after": new,
                "previous": previous,
            }


def lost_rows(before_table: Path) -> list[str]:
    """Return the IDs in an earlier table of retired IDs that the table now lacks."""
    if not before_table.is_file():
        return []  # Releases up to 0.1.13 have no table.
    earlier = json.loads(before_table.read_text(encoding="utf-8"))
    return sorted(earlier.keys() - retired_ids().keys())


def unknown_rows(before_table: Path, before: Mapping[str, Path]) -> list[str]:
    """Return the retired IDs that neither the earlier release nor its table had.

    Args:
        before_table: The table of retired IDs of the earlier release.
        before: All packs of that release, by module.
    """
    if not before_table.is_file():
        return []  # The first table also has IDs of releases before the last one.
    unknown = retired_ids().keys() - json.loads(before_table.read_text("utf-8")).keys()
    for path in before.values():
        uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            unknown -= {row[0] for row in db.execute("SELECT entity_id FROM entities")}
    return sorted(unknown)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--before-cache", type=Path)
    parser.add_argument("--after-cache", type=Path)
    parser.add_argument(
        "--after-build",
        action="store_true",
        help="Use current build catalog before syncing the candidate manifest",
    )
    parser.add_argument(
        "--bundled-ids",
        action="store_true",
        help="Check only the IDs, in the modules that ship with the package",
    )
    args = parser.parse_args()
    totals: Counter[str] = Counter()
    try:
        before = _packs(args.before, args.before_cache, bundled_only=args.bundled_ids)
        after = _packs(
            args.after,
            args.after_cache,
            build=args.after_build,
            bundled_only=args.bundled_ids,
        )
        table = args.before.parent / "_core" / "linking" / "data" / "retired_ids.json"
        for entity_id in lost_rows(table):
            totals["removed_row"] += 1
            print(json.dumps({"issue": "removed_row", "entity_id": entity_id}))
        # Without the packs that are downloaded, an ID of theirs would be unknown.
        for entity_id in [] if args.bundled_ids else unknown_rows(table, before):
            totals["unknown_row"] += 1
            print(json.dumps({"issue": "unknown_row", "entity_id": entity_id}))
        for row in losses(before, after, ids_only=args.bundled_ids):
            totals[str(row["issue"])] += 1
            print(json.dumps(row, sort_keys=True))
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        parser.error(str(error))
    print(f"Retention findings {dict(totals)}", file=sys.stderr)
    return int(bool(totals))


if __name__ == "__main__":
    raise SystemExit(main())
