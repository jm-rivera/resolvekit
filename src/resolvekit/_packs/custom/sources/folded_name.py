"""Exact name lookup for custom mentions typed without their accents."""

from resolvekit._packs.custom.sources.exact_name import evidence_for_names
from resolvekit._shared.sources.folded_name import FoldedNameSource


class CustomFoldedNameSource(FoldedNameSource):
    """Link a mention found by ``parse()`` to the custom owners of the accented name."""

    def __init__(self) -> None:
        super().__init__(
            name="custom_folded_exact_name", evidence_for_names=evidence_for_names
        )
