"""SymSpell-based typo-tolerant source for org entities."""

from typing import override

from rapidfuzz.distance import OSA

from resolvekit._core.model import (
    CandidateEvidence,
    GenerationContext,
)
from resolvekit._core.store import EntityStore
from resolvekit._core.util.name_words import without_legal_form
from resolvekit._shared.sources import SymSpellSource
from resolvekit._shared.sources.acronym_typos import without_acronym_typos
from resolvekit._shared.sources.other_meanings import without_other_meanings
from resolvekit._shared.sources.symspell_base import max_correction_distance

# One edit turns most three-letter acronyms into another organization's:
# "IFU", Denmark's development fund, would become "IFC".
_MIN_QUERY_LENGTH = 4
_MAX_EDITS = 2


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
            max_edit_distance=_MAX_EDITS,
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
        if _differs_before_legal_form(text_norm, corrected):
            return []
        return without_acronym_typos(text_norm, corrected, entity_ids, store)


def _differs_before_legal_form(text: str, corrected: str) -> bool:
    """Whether two names with a legal form are too far apart without it.

    The letters of the form allow more edits: "KONE Corporation" is as close to "ONEX
    CORPORATION" as a long name with two typos, and "KONE" is not close to "ONEX".
    A form that is misspelt itself, as in "Cmpany Limited", has fewer words than that of
    the name, and cannot be left out.
    """
    typed, stored = without_legal_form(text), without_legal_form(corrected)
    words = len(text.split()) - len(typed.split())
    if not words or words != len(corrected.split()) - len(stored.split()):
        return False
    allowed = (
        max_correction_distance(typed, _MAX_EDITS)
        if len(typed) >= _MIN_QUERY_LENGTH
        else 0
    )
    return OSA.distance(typed, stored, score_cutoff=allowed) > allowed
