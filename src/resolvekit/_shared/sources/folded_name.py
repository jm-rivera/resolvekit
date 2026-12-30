"""Exact name lookup for mentions typed without their accents."""

from collections.abc import Mapping, Sequence
from typing import Protocol, override

from resolvekit._core.engine import CandidateSource
from resolvekit._core.model import CandidateEvidence, GenerationContext, MatchTier


class NameEvidence(Protocol):
    """Builds a pack's evidence for the owners of stored names."""

    def __call__(
        self, ctx: GenerationContext, names: Sequence[str], *, source_name: str
    ) -> list[CandidateEvidence]: ...


class FoldedNameSource(CandidateSource):
    """Link a mention that ``parse()`` found to the owners of the accented name.

    The detector supplies the stored names. Without them, as in ``resolve()``,
    this source finds nothing. Its matches are spelling corrections.
    """

    tier = MatchTier.EXACT_NAME
    _links_detected_names = True

    def __init__(self, *, name: str, evidence_for_names: NameEvidence) -> None:
        """Create a folded-name source.

        Args:
            name: Unique name for this source (e.g. ``"org_folded_exact_name"``)
            evidence_for_names: The pack's evidence for the owners of stored names
        """
        self._name = name
        self._evidence_for_names = evidence_for_names

    @property
    @override
    def name(self) -> str:
        return self._name

    @override
    def should_stop(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Stop on any hit, because the detector found every owner of the name."""
        return True

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        if not ctx._detected_names:
            return []
        return self._evidence_for_names(ctx, ctx._detected_names, source_name=self.name)
