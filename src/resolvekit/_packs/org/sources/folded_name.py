"""Exact name lookup for org names typed without their accents."""

from collections.abc import Mapping, Sequence
from typing import override

from resolvekit._core.engine.name_lookup import name_keys
from resolvekit._core.model import CandidateEvidence, GenerationContext
from resolvekit._core.store import EntityStore
from resolvekit._packs.org._donor import agency_donor, context_names_donor
from resolvekit._packs.org.sources.exact_name import evidence_for_unaccented
from resolvekit._shared.sources.folded_name import AccentedNames, FoldedNameSource

# A shorter text without accents reads as an abbreviation.
_SHORTEST_NAME = 4


class OrgFoldedNameSource(FoldedNameSource):
    """Find the org owners of an accented name that was typed without its accents.

    For a mention that ``parse()`` found, the detector supplies the accented names.
    Otherwise they are looked up in the store, and a name that only national
    agencies have counts when the context names the country of one. "Ministère du
    travail" is the ministry of one donor in the data and part of the names of
    others.
    """

    def __init__(self) -> None:
        super().__init__(
            name="org_folded_exact_name", evidence_for_names=evidence_for_unaccented
        )
        self._names = AccentedNames()

    @override
    def should_skip(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Skip when the text as typed is a code, name or acronym."""
        return bool(found)

    @override
    def _warm_from(self, store: EntityStore) -> None:
        self._names.warm(store)

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        if ctx._detected_names:
            return super().generate(ctx)
        for key in name_keys(ctx.query):
            names = self._stored_spellings(ctx, key)
            evidence = evidence_for_unaccented(
                ctx, names, source_name=self.name, typed=key
            )
            if evidence:
                return evidence if _in_scope(evidence, ctx) else []
        return []

    def _stored_spellings(self, ctx: GenerationContext, text: str) -> tuple[str, ...]:
        if len(text) < _SHORTEST_NAME:
            return ()
        names = self._names.accented_names(ctx.store, text, deadline=ctx.deadline)
        if names and ctx.retain_eligible(ctx.store.lookup_name_exact(text)):
            return ()
        return names


def _in_scope(evidence: list[CandidateEvidence], ctx: GenerationContext) -> bool:
    donors = [agency_donor(item.entity_id) for item in evidence]
    return any(
        donor is None or not donor.isalpha() or context_names_donor(donor, ctx.context)
        for donor in donors
    )
