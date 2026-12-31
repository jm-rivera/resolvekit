"""Corrections that would give the acronym of another organization.

One letter turns "CEFTA" into "EFTA" and "UKAID" into "USAID". Most of these texts are
themselves the acronym of a body that the data does not have.
"""

from collections.abc import Collection

from resolvekit._core.model import EntityRecord
from resolvekit._core.store import EntityStore
from resolvekit._core.util.normalization import without_accents

# Acronyms up to this length are as close to each other: "UKAID" is one edit from
# "USAID", and "USDA" from "FSDA".
_ACRONYM_MAX_LENGTH = 5


def without_acronym_typos(
    text_norm: str,
    corrected: str,
    entity_ids: list[str],
    store: EntityStore,
    *,
    entity_types: Collection[str] | None = None,
) -> list[str]:
    """Leave out the entities that have *corrected* only as an acronym.

    A longer acronym is left out when the text is another name with a letter
    added. "UNITA" is as close to UNTA as to UNITAR. One of a single word is also left
    out when the text has an accent, because acronyms are written without. "Servië" is
    Serbia in Dutch, and one letter from SERVIR of Peru. Spaces do not count, so "UN DCO"
    is an acronym of five letters. The entities stay when the text is
    *corrected* with accents or without its spaces. "Nora D" is not NORAD.

    Args:
        text_norm: The text as typed, normalized.
        corrected: The stored name that the text is corrected to.
        entity_ids: The entities that the correction finds.
        store: The records of the entities.
        entity_types: The types that the rule applies to. None means every type.
    """
    letters = corrected.replace(" ", "")
    if not entity_ids or without_accents(text_norm) in {corrected, letters}:
        return entity_ids
    if (
        len(letters) > _ACRONYM_MAX_LENGTH
        and (text_norm.isascii() or not corrected.isascii() or " " in corrected)
        and not (
            len(text_norm) <= _ACRONYM_MAX_LENGTH
            and _adds_letter_to_name(text_norm, store)
        )
    ):
        return entity_ids
    entities = store.bulk_get_entities(entity_ids)
    return [
        eid
        for eid in entity_ids
        if eid in entities
        and not (
            (entity_types is None or entities[eid].entity_type in entity_types)
            and _is_acronym_of(corrected, entities[eid])
        )
    ]


def _adds_letter_to_name(text_norm: str, store: EntityStore) -> bool:
    return any(
        store.lookup_name_exact(text_norm[:i] + text_norm[i + 1 :])
        for i in range(len(text_norm))
    )


def _is_acronym_of(name_norm: str, entity: EntityRecord) -> bool:
    """Tell whether *name_norm* is an acronym and *entity* has a longer name too.

    "UNDP" and "BAsD" have several capitals, and "Sida" is stored as an acronym.
    "VALEO" is the only name of the company, so it is not one.
    """
    spellings = [name for name in entity.names if name.value_norm == name_norm]
    return any(
        name.kind == "acronym" or sum(map(str.isupper, name.value)) > 1
        for name in spellings
    ) and any(len(name.value_norm) > len(name_norm) for name in entity.names)
