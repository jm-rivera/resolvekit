"""The spelling dictionary of a DataPack."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path

from resolvekit._core.store.name_index import WHOLE_NAME, is_one_word
from resolvekit._core.store.sqlite_helpers import connect_sqlite


def build_symspell_dictionary(
    sqlite_path: Path, output_path: Path, *, include_words: bool = True
) -> None:
    """Build SymSpell frequency dictionary from names table.

    A name of the kind ``WHOLE_NAME`` is a term only if it has several words, and its
    words are no terms.

    Args:
        sqlite_path: Database with the names.
        output_path: File to write.
        include_words: Whether to add each word of a phrase as a term of its own.
    """
    with connect_sqlite(sqlite_path, row_factory=sqlite3.Row) as conn:
        rows = conn.execute(
            """
            SELECT value_norm AS term, COUNT(*) AS c, MIN(name_kind = ?) AS whole
            FROM names
            GROUP BY value_norm
            ORDER BY c DESC, value_norm ASC
            """,
            (WHOLE_NAME,),
        ).fetchall()
        # Phrases and single words share one dictionary, for lookup_compound. A
        # word's frequency is summed over the phrases that contain it.
        all_terms: dict[str, int] = {}
        word_counts: dict[str, int] = defaultdict(int)

        for row in rows:
            term = str(row["term"]).strip()
            if not term or (row["whole"] and is_one_word(term)):
                continue
            count = int(row["c"])
            all_terms[term] = count
            words = term.split()
            if include_words and not row["whole"] and len(words) >= 2:
                for word in words:
                    if len(word) >= 2:
                        word_counts[word] += count

        # A word that is also a whole term keeps the higher count.
        for word, count in word_counts.items():
            all_terms[word] = max(all_terms.get(word, 0), count)

        with output_path.open("w", encoding="utf-8") as handle:
            for term in sorted(all_terms):
                handle.write(f"{term}\t{all_terms[term]}\n")
