"""Typed enricher→pipeline contract and the single SQLite writer for it.

Enrichers are pure ``(db_path) -> GraphContribution`` functions: they read inputs
and compute rows to add, scopes to replace, and entity ids to remove, but never touch
the DB. ``apply_contribution`` is the only sink — it performs every INSERT/DELETE
inside one transaction, so the deferred-FTS-rebuild invariant is structural: no
enricher can rebuild FTS because no enricher writes.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from resolvekit.builder.sqlite.specs import insert_prefix
from resolvekit.builder.sqlite.write import apply_name_rows


@dataclass(frozen=True)
class RelationReplacementScope:
    """A relation target and type for which a contribution owns every row."""

    target_id: str
    relation_type: str


@dataclass
class GraphContribution:
    """Rows an enricher contributes to the staging entity graph.

    Table rows are flat dicts matching the SQLite columns (the same shape
    ``insert_normalized_payload`` consumes). ``relation_scopes_to_replace`` contains
    typed target/type pairs whose complete membership is authoritative for this
    contribution. ``relations_to_delete`` removes single edges, so an enricher can
    re-emit one with other dates. ``entity_ids_to_delete`` carries the entity-level filter/DELETE
    path; ``names_to_delete`` removes individual alias rows without dropping the
    entity (e.g. an upstream-injected label an enricher must un-claim). Constructed
    kwargs-only at call sites.
    """

    entities: list[dict[str, Any]] = field(default_factory=list)
    names: list[dict[str, Any]] = field(default_factory=list)
    codes: list[dict[str, Any]] = field(default_factory=list)
    relations: list[dict[str, Any]] = field(default_factory=list)
    relation_scopes_to_replace: list[RelationReplacementScope] = field(
        default_factory=list
    )
    # Each entry is ``{"entity_id": ..., "relation_type": ..., "target_id": ...}``.
    # Applied before the relation inserts, so an insert always wins.
    relations_to_delete: list[dict[str, Any]] = field(default_factory=list)
    entity_ids_to_delete: list[str] = field(default_factory=list)
    # Each entry is ``{"entity_id": ..., "value_norm": ...}`` — the normalized
    # name rows to remove. Keyed on value_norm so it deletes regardless of
    # surface form/language; applied after inserts so a delete always wins.
    names_to_delete: list[dict[str, Any]] = field(default_factory=list)
    entity_attrs: list[dict[str, Any]] = field(default_factory=list)
    entity_validity_updates: list[dict[str, Any]] = field(default_factory=list)


def apply_contribution(
    *, conn: sqlite3.Connection, contribution: GraphContribution
) -> dict[str, int]:
    """Write a contribution to ``conn`` and return per-table net row deltas.

    Kwargs-only. INSERT OR IGNORE is the default insertion behavior for every table;
    authoritative relation scopes and ``relations_to_delete`` remove their rows
    immediately before replacement relations are inserted. Entity removals cascade across
    names/codes/relations (by entity_id and by target_id) then entities, mirroring
    ``_build_region_filter_contribution``.

    The caller owns the transaction: open ``connect_sqlite(db, busy_timeout_ms=30000)``
    and wrap in ``transaction(conn)`` before calling.
    """
    before = _count_tables(conn)

    # INSERT OR IGNORE — not OR REPLACE — for all tables.
    conn.executemany(
        insert_prefix("entities", conflict="IGNORE") + " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                row["entity_id"],
                row["entity_type"],
                row["canonical_name"],
                row["canonical_name_norm"],
                row.get("valid_from"),
                row.get("valid_until"),
                _serialize_attrs(row.get("attrs_json")),
            )
            for row in contribution.entities
        ],
    )

    apply_name_rows(
        conn=conn,
        rows=[_name_tuple(n) for n in contribution.names],
    )

    conn.executemany(
        insert_prefix("codes", conflict="IGNORE") + " VALUES (?, ?, ?, ?)",
        [
            (
                row["entity_id"],
                row["system"],
                row["value"],
                row["value_norm"],
            )
            for row in contribution.codes
        ],
    )

    if contribution.relation_scopes_to_replace:
        conn.executemany(
            "DELETE FROM relations WHERE relation_type = ? AND target_id = ?",
            [
                (scope.relation_type, scope.target_id)
                for scope in contribution.relation_scopes_to_replace
            ],
        )

    if contribution.relations_to_delete:
        conn.executemany(
            "DELETE FROM relations "
            "WHERE entity_id = ? AND relation_type = ? AND target_id = ?",
            [
                (row["entity_id"], row["relation_type"], row["target_id"])
                for row in contribution.relations_to_delete
            ],
        )

    conn.executemany(
        insert_prefix("relations", conflict="IGNORE") + " VALUES (?, ?, ?, ?, ?)",
        [
            (
                row["entity_id"],
                row["relation_type"],
                row["target_id"],
                row.get("valid_from"),
                row.get("valid_until"),
            )
            for row in contribution.relations
        ],
    )

    if contribution.entity_ids_to_delete:
        ids = contribution.entity_ids_to_delete
        placeholders = ",".join("?" for _ in ids)
        for table in ("names", "codes", "relations"):
            conn.execute(
                f"DELETE FROM {table} WHERE entity_id IN ({placeholders})",
                ids,
            )
        conn.execute(
            f"DELETE FROM relations WHERE target_id IN ({placeholders})",
            ids,
        )
        conn.execute(
            f"DELETE FROM entities WHERE entity_id IN ({placeholders})",
            ids,
        )

    if contribution.names_to_delete:
        # Drop specific alias rows (entity stays). Runs after the name inserts so a
        # delete always wins, and like entity_ids_to_delete it leaves FTS to the
        # deferred downstream rebuild rather than touching it here.
        conn.executemany(
            "DELETE FROM names WHERE entity_id = ? AND value_norm = ?",
            [
                (str(row["entity_id"]), str(row["value_norm"]))
                for row in contribution.names_to_delete
            ],
        )

    # TODO: batch this for large packs
    for row in contribution.entity_attrs:
        entity_id = str(row["entity_id"])
        patch = dict(row["attrs"])
        existing = conn.execute(
            "SELECT attrs_json FROM entities WHERE entity_id = ?", (entity_id,)
        ).fetchone()
        if existing is None:
            continue
        merged = json.loads(existing[0]) if existing[0] else {}
        merged.update(patch)
        conn.execute(
            "UPDATE entities SET attrs_json = ? WHERE entity_id = ?",
            (json.dumps(merged, sort_keys=True), entity_id),
        )

    for row in contribution.entity_validity_updates:
        conn.execute(
            "UPDATE entities SET valid_from = ?, valid_until = ? WHERE entity_id = ?",
            (row.get("valid_from"), row.get("valid_until"), str(row["entity_id"])),
        )

    after = _count_tables(conn)
    return {k: after[k] - before[k] for k in after}


def _count_tables(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in ("entities", "names", "codes", "relations")
    }


def _serialize_attrs(attrs: Any) -> str:
    """Serialize attrs_json to a string; accepts str or dict."""
    if isinstance(attrs, str):
        return attrs
    return json.dumps(attrs or {})


def _name_tuple(row: dict[str, Any]) -> tuple[str, str, str, str, str, str, int]:
    """Convert a names dict to the 7-tuple expected by apply_name_rows."""
    return (
        str(row["entity_id"]),
        str(row["name_kind"]),
        str(row["value"]),
        str(row["value_norm"]),
        str(row.get("lang") or ""),
        str(row.get("script") or ""),
        int(row.get("is_preferred", 0)),
    )
