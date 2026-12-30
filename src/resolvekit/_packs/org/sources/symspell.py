"""SymSpell-based typo-tolerant source for org entities."""

from typing import override

from resolvekit._core.model import (
    CandidateEvidence,
    GenerationContext,
)
from resolvekit._core.store import EntityStore
from resolvekit._shared.sources import SymSpellSource
from resolvekit._shared.sources.acronym_typos import without_acronym_typos
from resolvekit._shared.sources.other_meanings import without_other_meanings

# One edit turns most three-letter acronyms into another organization's:
# "IFU", Denmark's development fund, would become "IFC".
_MIN_QUERY_LENGTH = 4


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
    def _accepted(
        self, text_norm: str, corrected: str, entity_ids: list[str], store: EntityStore
    ) -> list[str]:
        return without_acronym_typos(text_norm, corrected, entity_ids, store)
