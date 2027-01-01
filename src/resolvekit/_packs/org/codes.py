"""Codes of organizations."""

import re
from typing import Final

from resolvekit._core.engine import CodeOwner, CodeQuery
from resolvekit._core.linking.record_links import shared_code_owners
from resolvekit._shared.codes import identifier_owners

# The shipped modules hold publisher codes in these systems that are also
# countries, agencies or common words: "807" is North Macedonia's ISO number and
# UNEP's donor code. Their shipped rows resolve only when the caller names the
# system; user data in the same systems still matches bare text.
_EXPLICIT_CODE_SYSTEMS: Final = frozenset(
    {"oecd:provider", "wb:ids:counterpart", "fec:party", "elstat"}
)

_WIKIDATA: Final = re.compile(r"q\d+")


def find_codes(asked: CodeQuery) -> list[CodeOwner]:
    """Return the organizations that have the text as a code."""
    key = asked.key
    if _WIKIDATA.fullmatch(key) and (
        owners := asked.store.lookup_code("wikidata", key)
    ):
        return [CodeOwner(entity_id, "wikidata") for entity_id in owners]
    return (
        _own_codes_as_typed(asked)
        or [
            CodeOwner(entity_id, system)
            for entity_id, system in asked.store.lookup_code_any(key)
            if _matches_bare_text(entity_id, system, asked)
        ]
        or identifier_owners(asked)
    )


def _own_codes_as_typed(asked: CodeQuery) -> list[CodeOwner]:
    """Return the owners of a text with punctuation as a code in the caller's data.

    Codes are stored with their punctuation, which the normalized text loses: "1.1"
    would find the code "11".
    """
    typed = " ".join(asked.query.raw_text.casefold().split())
    if typed == asked.key:
        return []
    return [
        CodeOwner(entity_id, system)
        for entity_id, system in asked.store.lookup_code_any(typed)
        if entity_id in asked.store.lookup_user_code(system, typed)
    ]


def _matches_bare_text(entity_id: str, system: str, asked: CodeQuery) -> bool:
    """Whether a code may match when the caller does not name its system.

    A shared code matches only on the record it belongs to. "807" is North
    Macedonia's ISO number and the code UNEP shares with the UN record, so it
    does not find UNEP. A code the caller added always matches.
    """
    shipped_code_matches = (
        system not in _EXPLICIT_CODE_SYSTEMS
        and not shared_code_owners(asked.store.get_entity(entity_id), system)
    )
    return shipped_code_matches or entity_id in asked.store.lookup_user_code(
        system, asked.key
    )
