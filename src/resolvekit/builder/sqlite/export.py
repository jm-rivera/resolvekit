"""SQLite datapack export and subset-selection helpers."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from resolvekit._core.store.name_index import rebuild_name_index
from resolvekit._shared.build.schema import SCHEMA_SQL
from resolvekit.builder.area_links import areas_above
from resolvekit.builder.models import EntityFilter
from resolvekit.builder.sqlite.context import attached_db, connect_sqlite, transaction
from resolvekit.builder.sqlite.specs import insert_prefix
from resolvekit.builder.sqlite.write import ensure_sqlite_schema


def compute_selected_ids(source_db: Path, entity_filter: EntityFilter) -> set[str]:
    """Compute filtered entity IDs for datapack export."""
    with connect_sqlite(source_db, row_factory=sqlite3.Row) as conn:
        selected = _select_ids_by_filter(conn, entity_filter)
        return _expand_relation_targets(conn, selected, entity_filter)


def copy_subset_to_datapack(
    source_db: Path,
    target_db: Path,
    selected_ids: set[str],
    *,
    allowed_targets: set[str] | None = None,
    schema_sql: str = SCHEMA_SQL,
) -> None:
    """Copy selected rows from staging DB into datapack DB.

    When *allowed_targets* is given, relation edges are copied only when their
    ``target_id`` is in that set, which drops edges to entities that no pack
    ships. Pass every shipped entity id across all packs (this build plus other
    domains on disk) so cross-pack and cross-domain edges are kept. ``None``
    copies every edge from a selected entity regardless of target.

    *schema_sql* creates the target. Pass an earlier schema to reproduce a pack
    that was published with it.
    """
    # ``executescript`` autocommits, so create the schema outside the transaction.
    ensure_sqlite_schema(target_db, schema_sql=schema_sql)

    with (
        connect_sqlite(target_db, busy_timeout_ms=30000) as conn,
        transaction(conn),
        attached_db(conn, alias="src", db_path=source_db),
    ):
        conn.execute(
            "CREATE TEMP TABLE selected_ids(entity_id TEXT PRIMARY KEY NOT NULL)"
        )
        conn.executemany(
            "INSERT OR IGNORE INTO selected_ids(entity_id) VALUES (?)",
            [(entity_id,) for entity_id in sorted(selected_ids)],
        )
        if allowed_targets is not None:
            conn.execute(
                "CREATE TEMP TABLE allowed_targets(entity_id TEXT PRIMARY KEY NOT NULL)"
            )
            conn.executemany(
                "INSERT OR IGNORE INTO allowed_targets(entity_id) VALUES (?)",
                [(entity_id,) for entity_id in sorted(allowed_targets)],
            )
        conn.execute(
            insert_prefix("entities")
            + """
            SELECT
                e.entity_id, e.entity_type, e.canonical_name, e.canonical_name_norm,
                e.valid_from, e.valid_until, e.attrs_json
            FROM src.entities e
            INNER JOIN selected_ids s ON e.entity_id = s.entity_id
            """
        )
        conn.execute(
            insert_prefix("names")
            + """
            SELECT
                n.entity_id, n.name_kind, n.value, n.value_norm,
                n.lang, n.script, n.is_preferred
            FROM src.names n
            INNER JOIN selected_ids s ON n.entity_id = s.entity_id
            """
        )
        conn.execute(
            insert_prefix("codes")
            + """
            SELECT
                c.entity_id, c.system, c.value, c.value_norm
            FROM src.codes c
            INNER JOIN selected_ids s ON c.entity_id = s.entity_id
            """
        )
        target_filter = (
            "INNER JOIN allowed_targets a ON r.target_id = a.entity_id"
            if allowed_targets is not None
            else ""
        )
        conn.execute(
            insert_prefix("relations")
            + f"""
            SELECT
                r.entity_id, r.relation_type, r.target_id, r.valid_from, r.valid_until
            FROM src.relations r
            INNER JOIN selected_ids s1 ON r.entity_id = s1.entity_id
            {target_filter}
            """
        )
        rebuild_name_index(conn)


def copy_links_above(
    source_db: Path, target_db: Path, *, allowed_targets: set[str] | None = None
) -> None:
    """Copy the links of the areas above the places of a datapack into it.

    Those areas can be in other packs, which may not be loaded. *allowed_targets* is
    as in :func:`copy_subset_to_datapack`.
    """
    with connect_sqlite(source_db) as source:
        links = source.execute(
            """
            SELECT r.entity_id, r.relation_type, r.target_id, r.valid_from, r.valid_until
            FROM relations r
            INNER JOIN entities e ON r.entity_id = e.entity_id
            WHERE r.relation_type = 'contained_in'
              AND (e.entity_type = 'geo.city' OR e.entity_type LIKE 'geo.admin%')
            """
        ).fetchall()
    parents: dict[str, list[str]] = {}
    for place, _, parent, _, _ in links:
        parents.setdefault(place, []).append(parent)
    with connect_sqlite(target_db) as conn, transaction(conn):
        held = [key for (key,) in conn.execute("SELECT entity_id FROM entities")]
        above = areas_above(held, parents=parents)
        conn.executemany(
            insert_prefix("relations") + " VALUES (?, ?, ?, ?, ?)",
            [
                link
                for link in sorted(links, key=lambda link: (link[0], link[2]))
                if link[0] in above
                and (allowed_targets is None or link[2] in allowed_targets)
            ],
        )


def _select_ids_by_filter(
    conn: sqlite3.Connection,
    entity_filter: EntityFilter,
) -> set[str]:
    where_parts: list[str] = ["1=1"]
    params: list[Any] = []

    if entity_filter.include_entity_types:
        types = ",".join("?" for _ in entity_filter.include_entity_types)
        ids = ",".join("?" for _ in entity_filter.extra_entity_ids)
        where_parts.append(f"(entity_type IN ({types}) OR entity_id IN ({ids}))")
        params.extend(entity_filter.include_entity_types)
        params.extend(entity_filter.extra_entity_ids)

    if entity_filter.exclude_entity_ids:
        placeholders = ",".join("?" for _ in entity_filter.exclude_entity_ids)
        where_parts.append(f"entity_id NOT IN ({placeholders})")
        params.extend(entity_filter.exclude_entity_ids)

    query = f"SELECT entity_id FROM entities WHERE {' AND '.join(where_parts)}"
    return {str(row["entity_id"]) for row in conn.execute(query, params).fetchall()}


def _expand_relation_targets(
    conn: sqlite3.Connection,
    selected: set[str],
    entity_filter: EntityFilter,
) -> set[str]:
    if not entity_filter.include_relation_targets or not selected:
        return selected

    conn.execute(
        "CREATE TEMP TABLE IF NOT EXISTS tmp_selected(entity_id TEXT PRIMARY KEY)"
    )
    conn.execute("DELETE FROM tmp_selected")
    conn.executemany(
        "INSERT OR IGNORE INTO tmp_selected(entity_id) VALUES (?)",
        [(entity_id,) for entity_id in selected],
    )

    rows = conn.execute(
        """
        SELECT DISTINCT r.target_id
        FROM relations r
        INNER JOIN tmp_selected s ON s.entity_id = r.entity_id
        """
    ).fetchall()
    for row in rows:
        selected.add(str(row["target_id"]))
    return selected
