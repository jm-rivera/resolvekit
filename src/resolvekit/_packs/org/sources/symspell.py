"""SymSpell-based typo-tolerant source for org entities."""

from typing import override

from resolvekit._core.model import (
    CandidateEvidence,
    EntityRecord,
    GenerationContext,
)
from resolvekit._core.store import EntityStore
from resolvekit._shared.sources import SymSpellSource
from resolvekit._shared.sources.other_meanings import without_other_meanings

# One edit turns most three-letter acronyms into another organization's:
# "IFU", Denmark's development fund, would become "IFC".
_MIN_QUERY_LENGTH = 4

# Acronyms up to this length are as close to each other: "UKAID" is one edit from
# "USAID", and "USDA" from "FSDA".
_ACRONYM_MAX_LENGTH = 5


class OrgSymSpellSource(SymSpellSource):
    """SymSpell-based typo correction for org names.

    Uses a pre-built dictionary of org names for fast correction.
    Falls back gracefully if dictionary unavailable or symspellpy not installed.
    """

    def __init__(self, dictionary_path: str | None = None) -> None:
        super().__init__(
            name="org_symspell",
            domain="org",
            dictionary_path=dictionary_path,
            matched_field="symspell_correction",
            min_query_length=_MIN_QUERY_LENGTH,
            filter_entity_types=True,
        )

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        return without_other_meanings(ctx, super().generate(ctx), source_name=self.name)

    @override
    def _owners(
        self, text_norm: str, corrected: str, store: EntityStore, *, scoped: bool
    ) -> list[str]:
        """Leave out the entities that have *corrected* only as an acronym.

        A longer acronym is left out when the text is another name with a letter
        added. "UNITA" is as close to UNTA as to UNITAR.
        """
        entity_ids = super()._owners(text_norm, corrected, store, scoped=scoped)
        if not entity_ids or (
            len(corrected) > _ACRONYM_MAX_LENGTH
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
            if eid in entities and not _is_acronym_of(corrected, entities[eid])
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
