"""Lookups of the identifiers of records, for the codes of several packs."""

from typing import Final

from resolvekit._core.engine import CodeOwner, CodeQuery

# Systems whose codes are the identifiers of records, looked up as typed.
_IDENTIFIER_SYSTEMS: Final = ("dcid", "undata")


def identifier_owners(asked: CodeQuery) -> list[CodeOwner]:
    """Return the record with the text as an identifier, or the one that replaced it.

    Name normalization removes the punctuation of identifiers such as
    ``dc/s/WorldBank``, so they are looked up as typed.
    """
    identifier = asked.query.raw_text.strip().lower()
    for find in (asked.store.lookup_code, asked.replacements):
        for system in _IDENTIFIER_SYSTEMS:
            if owners := find(system, identifier):
                return [CodeOwner(entity_id, system) for entity_id in owners]
    return []
