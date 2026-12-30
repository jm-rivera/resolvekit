"""Exact name lookup for custom names typed without their accents."""

from resolvekit._packs.custom.sources.exact_name import evidence_for_names
from resolvekit._shared.sources.folded_name import FoldedNameSource


class CustomFoldedNameSource(FoldedNameSource):
    """Find the custom owners of an accented name that was typed without its accents."""

    def __init__(self) -> None:
        super().__init__(
            name="custom_folded_exact_name", evidence_for_names=evidence_for_names
        )
