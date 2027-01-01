"""Codes of the generic pack."""

from resolvekit._core.engine import CodeOwner, CodeQuery


def find_codes(asked: CodeQuery) -> list[CodeOwner]:
    """Return the records with the text as a code of any system."""
    return [CodeOwner(*hit) for hit in asked.store.lookup_code_any(asked.key)]
