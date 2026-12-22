"""Find losses across a pair of unpacked ResolveKit releases, including tier moves."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from resolvekit.builder.datapack_layout import module_pack_dir
from resolvekit.builder.module_catalog import catalog_entries
from resolvekit.builder.utils import sha256_file
from resolvekit.core.module_registry import load_module_metadata
from resolvekit.core.remote import cached_module_path


def _packs(root: Path, cache: Path | None, *, build: bool = False) -> dict[str, Path]:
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
            # Match sync_manifest: the catalog also includes unbuilt recipes.
            # A missing previously shipped pack still surfaces as removed IDs.
            if build:
                continue
            raise ValueError(f"Missing module {module} in {root}")
        meta = load_module_metadata(module, folder, overrides=overrides)
        if meta.module_id != module:
            raise ValueError(f"Incorrect metadata for {module} in {root}")
        path = folder / meta.store_file
        if meta.distribution == "remote":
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
                       FROM pack.entities""",
                    (side, module),
                )
                db.execute(
                    """INSERT OR IGNORE INTO labels
                       SELECT ?, entity_id, value_norm FROM pack.names
                       WHERE ? = 1 OR value <> entity_id""",
                    (side, side),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Duplicate or invalid entity in {module}") from exc
        finally:
            db.execute("DETACH DATABASE pack")


# Join on the stable ID across all packs so a tier move cannot hide a loss.
_LOSSES = """
SELECT 'removed' AS issue, b.id, b.module, a.module, b.name AS previous
FROM records b LEFT JOIN records a ON a.side=1 AND b.id=a.id
WHERE b.side=0 AND a.id IS NULL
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
JOIN records a ON a.side=1 AND n.id=a.id
WHERE n.side=0 AND NOT EXISTS (
    SELECT 1 FROM labels m WHERE m.side=1 AND m.id=n.id AND m.norm=n.norm
)
ORDER BY 1, 2, 5
"""


def losses(
    before: dict[str, Path], after: dict[str, Path]
) -> Iterator[dict[str, object]]:
    """Compare stable IDs on disk without loading all names into Python memory."""
    with closing(sqlite3.connect("", uri=True)) as db:
        db.executescript("""
            CREATE TABLE records(side, id TEXT, module, name, score, PRIMARY KEY(side,id)) WITHOUT ROWID;
            CREATE TABLE labels(side, id TEXT, norm TEXT, PRIMARY KEY(side,id,norm)) WITHOUT ROWID;
        """)
        _load(db, 0, before)
        _load(db, 1, after)
        for issue, eid, old, new, previous in db.execute(_LOSSES):
            yield {
                "issue": issue,
                "entity_id": eid,
                "before": old,
                "after": new,
                "previous": previous,
            }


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
    args = parser.parse_args()
    totals: Counter[str] = Counter()
    try:
        before = _packs(args.before, args.before_cache)
        after = _packs(args.after, args.after_cache, build=args.after_build)
        for row in losses(before, after):
            totals[str(row["issue"])] += 1
            print(json.dumps(row, sort_keys=True))
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        parser.error(str(error))
    print(f"Retention findings {dict(totals)}", file=sys.stderr)
    return int(bool(totals))


if __name__ == "__main__":
    raise SystemExit(main())
