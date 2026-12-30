"""Typed contract between enrichers and pipeline, and its single SQLite writer.

Enrichers are ``(db_path) -> GraphContribution`` functions. They compute rows to
add and remove but do not write the DB. ``apply_contribution`` performs every
INSERT and DELETE, so no enricher can rebuild FTS before the deferred rebuild.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from resolvekit.builder.sqlite.specs import insert_prefix
from resolvekit.builder.sqlite.write import apply_name_rows


@dataclass
class GraphContribution:
    """Rows an enricher contributes to the staging entity graph.

    Table rows are flat dicts matching the SQLite columns, the shape that
    ``insert_normalized_payload`` consumes. ``relations_to_delete`` removes single
    edges, so an enricher can drop one or re-emit it with other dates.
    ``entity_ids_to_delete`` removes whole entities. ``names_to_delete`` removes
    single alias rows and keeps the entity. ``canonical_names`` replaces the name that
    is shown for an entity, and keeps the old one as an alias. ``corrected_codes``
    replaces a code that the source data has wrong. ``entity_types`` replaces the type
    of an entity. ``respelled_names`` replaces the capitals in which an alias is stored.
    """

    entities: list[dict[str, Any]] = field(default_factory=list)
    names: list[dict[str, Any]] = field(default_factory=list)
    codes: list[dict[str, Any]] = field(default_factory=list)
    relations: list[dict[str, Any]] = field(default_factory=list)
    # Each entry is ``{"entity_id": ..., "relation_type": ..., "target_id": ...}``.
    # Applied before the relation inserts, so an insert always wins.
    relations_to_delete: list[dict[str, Any]] = field(default_factory=list)
    entity_ids_to_delete: list[str] = field(default_factory=list)
    # Each entry is ``{"entity_id": ..., "value_norm": ...}``, and can have a ``lang``.
    # Without one, the name goes in every language. Applied after the inserts, so a
    # delete always wins.
    names_to_delete: list[dict[str, Any]] = field(default_factory=list)
    entity_attrs: list[dict[str, Any]] = field(default_factory=list)
    entity_validity_updates: list[dict[str, Any]] = field(default_factory=list)
    # Each entry is a row of ``name_row()``.
    canonical_names: list[dict[str, Any]] = field(default_factory=list)
    # Rows of ``codes`` that replace the entity's code in the same system.
    corrected_codes: list[dict[str, Any]] = field(default_factory=list)
    # Each entry is ``{"entity_id": ..., "entity_type": ...}``.
    entity_types: list[dict[str, Any]] = field(default_factory=list)
    # Rows of ``names``. Every alias of the entity with the same ``value_norm`` gets
    # their ``value``.
    respelled_names: list[dict[str, Any]] = field(default_factory=list)


def name_row(
    entity_id: str,
    value: str,
    *,
    value_norm: str,
    name_kind: str = "alias",
    lang: str = "en",
    is_preferred: int = 0,
) -> dict[str, Any]:
    """Build one ``names`` row."""
    return {
        "entity_id": entity_id,
        "name_kind": name_kind,
        "value": value,
        "value_norm": value_norm,
        "lang": lang,
        "script": "",
        "is_preferred": is_preferred,
    }


def relation_row(
    entity_id: str,
    relation_type: str,
    target_id: str,
    *,
    valid_from: str | None = None,
    valid_until: str | None = None,
) -> dict[str, Any]:
    """Build one ``relations`` row."""
    return {
        "entity_id": entity_id,
        "relation_type": relation_type,
        "target_id": target_id,
        "valid_from": valid_from,
        "valid_until": valid_until,
    }


def apply_contribution(
    *, conn: sqlite3.Connection, contribution: GraphContribution
) -> dict[str, int]:
    """Write a contribution to ``conn`` and return per-table net row deltas.

    Inserts use INSERT OR IGNORE. ``relations_to_delete`` removes its rows just
    before relations are inserted. Entity removals cascade across names, codes and
    relations (by entity_id and target_id), then entities.

    The caller owns the transaction: open ``connect_sqlite(db, busy_timeout_ms=30000)``
    and wrap in ``transaction(conn)`` before calling.
    """
    before = _count_tables(conn)

    # OR IGNORE keeps existing rows. OR REPLACE overwrites them.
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
    _prefer_names(conn, contribution.names)
    conn.executemany(
        "UPDATE names SET value = ? "
        "WHERE entity_id = ? AND value_norm = ? AND name_kind = 'alias'",
        [
            (row["value"], row["entity_id"], row["value_norm"])
            for row in contribution.respelled_names
        ],
    )

    for conflict, codes in (
        ("IGNORE", contribution.codes),
        ("REPLACE", contribution.corrected_codes),
    ):
        conn.executemany(
            insert_prefix("codes", conflict=conflict) + " VALUES (?, ?, ?, ?)",
            [
                (
                    row["entity_id"],
                    row["system"],
                    row["value"],
                    row["value_norm"],
                )
                for row in codes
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

    for row in contribution.canonical_names:
        _replace_canonical_name(conn, row)

    if contribution.names_to_delete:
        # After the name inserts, so a delete wins. FTS is rebuilt later.
        conn.executemany(
            "DELETE FROM names WHERE entity_id = ? AND value_norm = ? "
            "AND lang = coalesce(?, lang)",
            [
                (str(row["entity_id"]), str(row["value_norm"]), row.get("lang"))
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
            (json.dumps(merged, sort_keys=True, allow_nan=False), entity_id),
        )

    conn.executemany(
        "UPDATE entities SET entity_type = ? WHERE entity_id = ?",
        [(row["entity_type"], row["entity_id"]) for row in contribution.entity_types],
    )

    for row in contribution.entity_validity_updates:
        conn.execute(
            "UPDATE entities SET valid_from = ?, valid_until = ? WHERE entity_id = ?",
            (row.get("valid_from"), row.get("valid_until"), str(row["entity_id"])),
        )

    after = _count_tables(conn)
    return {k: after[k] - before[k] for k in after}


def _prefer_names(conn: sqlite3.Connection, names: list[dict[str, Any]]) -> None:
    """Mark the preferred ones of *names*, which can be stored in another spelling.

    Takes the mark from the other aliases of the entity in that language.
    """
    for row in names:
        if row.get("is_preferred") and row["name_kind"] == "alias":
            conn.execute(
                "UPDATE names SET is_preferred = (value_norm = ? AND script = ?) "
                "WHERE entity_id = ? AND lang = ? AND name_kind = 'alias'",
                (row["value_norm"], row["script"], row["entity_id"], row["lang"]),
            )
            conn.execute(
                "UPDATE names SET value = ? WHERE entity_id = ? AND lang = ? "
                "AND name_kind = 'alias' AND is_preferred",
                (row["value"], row["entity_id"], row["lang"]),
            )


def _replace_canonical_name(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    """Show an entity with another name, and keep the old one as an alias."""
    entity_id = str(row["entity_id"])
    shown = conn.execute(
        "SELECT 1 FROM entities WHERE entity_id = ? AND canonical_name = ?",
        (entity_id, row["value"]),
    ).fetchone()
    if shown:
        return
    conn.execute(
        "INSERT OR IGNORE INTO names "
        "SELECT entity_id, 'alias', value, value_norm, lang, script, 0 FROM names "
        "WHERE entity_id = ? AND name_kind = 'canonical'",
        (entity_id,),
    )
    conn.execute(
        "DELETE FROM names WHERE entity_id = ? AND name_kind = 'canonical'",
        (entity_id,),
    )
    apply_name_rows(conn=conn, rows=[_name_tuple(row)])
    conn.execute(
        "UPDATE entities SET canonical_name = ?, canonical_name_norm = ? "
        "WHERE entity_id = ?",
        (row["value"], row["value_norm"], entity_id),
    )


def _count_tables(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in ("entities", "names", "codes", "relations")
    }


def _serialize_attrs(attrs: Any) -> str:
    """Serialize attrs_json to a string; accepts str or dict.

    Raises:
        ValueError: If a value is NaN or infinite. SQLite could not read the row's
            prominence and country code.
    """
    if isinstance(attrs, str):
        return attrs
    return json.dumps(attrs or {}, allow_nan=False)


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
