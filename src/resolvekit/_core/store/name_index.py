"""Which stored names the search indexes hold.

Every build of an index reads the rule here: the full-text index of a pack and of a
composed store, and the spelling dictionary.
"""

import sqlite3
from typing import Final

from rapidfuzz.distance import OSA

from resolvekit._core.util.normalization import match_text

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


def is_one_word(value_norm: str) -> bool:
    """Tell whether a whole name is one word, which allows no typing error.

    "haute-volta" is two words.
    """
    return " " not in match_text(value_norm)


def writes_whole_name(text_norm: str, value_norm: str) -> bool:
    """Tell whether a text is the whole name, or has one wrong letter in several words.

    Accents, apostrophes and hyphens do not count: "haute volta" is "haute-volta".
    """
    text, value = match_text(text_norm), match_text(value_norm)
    if is_one_word(value):
        return text == value
    return OSA.distance(text, value, score_cutoff=1) <= 1
