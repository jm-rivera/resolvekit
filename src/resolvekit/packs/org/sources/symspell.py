"""SymSpell-based typo-tolerant source for org entities."""

from typing import override

from resolvekit.core.model import CandidateEvidence, EntityRecord, GenerationContext
from resolvekit.core.store import EntityStore
from resolvekit.core.util.name_words import adds_legal_form
from resolvekit.shared.sources import SymSpellSource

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

    def __init__(
        self,
        dictionary_path: str | None = None,
        max_edit_distance: int = 2,
        prefix_length: int = 7,
    ):
        super().__init__(
            name="org_symspell",
            domain="org",
            dictionary_path=dictionary_path,
            max_edit_distance=max_edit_distance,
            prefix_length=prefix_length,
            matched_field="symspell_correction",
            min_query_length=_MIN_QUERY_LENGTH,
        )

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        """Leave out corrections that make another word of a legal form.

        "World Bank Inc" is not a misspelt "World Bank IDA".
        """
        return [
            evidence
            for evidence in super().generate(ctx)
            if not adds_legal_form(ctx.text_norm, evidence.matched_value or "")
        ]

    @override
    def _owners(
        self, text_norm: str, corrected: str, store: EntityStore, *, scoped: bool
    ) -> list[str]:
        """Leave out the entities that have *corrected* only as an acronym."""
        entity_ids = super()._owners(text_norm, corrected, store, scoped=scoped)
        if len(corrected) > _ACRONYM_MAX_LENGTH or not entity_ids:
            return entity_ids
        entities = store.bulk_get_entities(entity_ids)
        return [
            eid
            for eid in entity_ids
            if eid in entities and not _is_acronym_of(corrected, entities[eid])
        ]


def _is_acronym_of(name_norm: str, entity: EntityRecord) -> bool:
    """Tell whether *name_norm* is in capitals and *entity* has a longer name too.

    "UNDP" is. "VALEO" is the only name of the company, so it is not.
    """
    spellings = [name for name in entity.names if name.value_norm == name_norm]
    return all(name.value.isupper() for name in spellings) and any(
        len(name.value_norm) > len(name_norm) for name in entity.names
    )
