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

from resolvekit.builder.datapack_layout import iter_datapack_dirs
from resolvekit.builder.utils import sha256_file
from resolvekit.core.datapack import DataPackMetadata


def _packs(root: Path, cache: Path | None) -> dict[str, Path]:
    """Require every declared SQLite store, with the expected content digest."""
    packs: dict[str, Path] = {}
    for folder in iter_datapack_dirs(datapacks_root=root):
        meta = DataPackMetadata.from_file(folder / "metadata.json")
        module = meta.module_id
        if module in packs:
            raise ValueError(f"Duplicate module {module} in {root}")
        path = folder / meta.store_file
        if meta.distribution == "remote":
            if not meta.remote_artifacts or "sqlite" not in meta.remote_artifacts:
                raise ValueError(f"Missing remote SQLite spec for {module}")
            expected = meta.remote_artifacts["sqlite"].sha256
            if not path.is_file() and cache is not None:
                path = cache / module / meta.store_file
        else:
            expected = (meta.checksums or {}).get("sqlite")
        if not expected or sha256_file(path) != expected:
            raise ValueError(
                f"Missing or mismatched SQLite checksum for {module} in {root}"
            )
        packs[module] = path

    manifest = root / "manifest.json"
    if manifest.exists():
        entries = json.loads(manifest.read_text(encoding="utf-8"))["modules"]
        missing = {entry["module_id"] for entry in entries} - packs.keys()
        if missing:
            raise ValueError(f"Missing modules in {root} {sorted(missing)}")
    if not packs:
        raise ValueError(f"No data packs in {root}")
    return packs


def _load(db: sqlite3.Connection, side: int, packs: dict[str, Path]) -> None:
    for module, path in packs.items():
        db.execute("ATTACH DATABASE ? AS pack", (path.resolve().as_uri() + "?mode=ro",))
        try:
            with db:
                db.execute(
                    """INSERT INTO records
                       SELECT ?, entity_id, ?, canonical_name, json_extract(attrs_json, '$.prominence')
                       FROM pack.entities""",
                    (side, module),
                )
                db.execute(
                    """INSERT OR IGNORE INTO labels
                       SELECT ?, entity_id, value_norm FROM pack.names
                       WHERE value <> entity_id""",
                    (side,),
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
    args = parser.parse_args()
    before = _packs(args.before, args.before_cache)
    after = _packs(args.after, args.after_cache)
    totals: Counter[str] = Counter()
    for row in losses(before, after):
        totals[str(row["issue"])] += 1
        print(json.dumps(row, sort_keys=True))
    print(f"Retention findings {dict(totals)}", file=sys.stderr)
    return int(bool(totals))


if __name__ == "__main__":
    raise SystemExit(main())
