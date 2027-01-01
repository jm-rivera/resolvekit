"""Which stored names the full-text index of a pack or a composed store holds."""

import sqlite3
from typing import Final

# The kind of a name that matches only as a whole, such as a formal or former name. Its
# words are ordinary ("Republic") or belong to other names, so they are not indexed.
WHOLE_NAME: Final = "whole"


def rebuild_name_index(conn: sqlite3.Connection) -> None:
    """Fill the full-text index from the names table, without the whole names."""
    conn.execute("INSERT INTO names_fts(names_fts) VALUES('rebuild')")
    conn.execute(
        "INSERT INTO names_fts(names_fts, rowid, entity_id, value_norm)"
        " SELECT 'delete', rowid, entity_id, value_norm FROM names"
        " WHERE name_kind = ?",
        (WHOLE_NAME,),
    )
