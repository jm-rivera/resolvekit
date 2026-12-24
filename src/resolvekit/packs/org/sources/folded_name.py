"""Exact name lookup for mentions typed without their accents."""

from typing import override

from resolvekit.core.engine import CandidateSource
from resolvekit.core.model import CandidateEvidence, GenerationContext, MatchTier
from resolvekit.packs.org.sources.exact_name import evidence_for_unaccented

FOLDED_NAME_SOURCE = "org_folded_exact_name"


class OrgFoldedNameSource(CandidateSource):
    """Link a mention that ``parse()`` found to the owners of the accented name.

    The detector supplies the stored names. Without them, as in ``resolve()``,
    this source finds nothing. Its matches are spelling corrections.
    """

    _links_detected_names = True

    @property
    @override
    def name(self) -> str:
        return FOLDED_NAME_SOURCE

    @property
    @override
    def tier(self) -> MatchTier:
        return MatchTier.EXACT_NAME

    @override
    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "org"

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        if not ctx._detected_names:
            return []
        return evidence_for_unaccented(ctx, ctx._detected_names, source_name=self.name)
