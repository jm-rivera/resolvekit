"""Exact name lookup for mentions typed without their accents."""

from collections.abc import Mapping, Sequence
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

    tier = MatchTier.EXACT_NAME
    _links_detected_names = True

    @property
    @override
    def name(self) -> str:
        return FOLDED_NAME_SOURCE

    @override
    def should_stop(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Stop on any hit, because the detector found every owner of the name."""
        return True

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        if not ctx._detected_names:
            return []
        return evidence_for_unaccented(ctx, ctx._detected_names, source_name=self.name)
