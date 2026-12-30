"""Exact name lookup for org mentions typed without their accents."""

from resolvekit._packs.org.sources.exact_name import evidence_for_unaccented
from resolvekit._shared.sources.folded_name import FoldedNameSource


class OrgFoldedNameSource(FoldedNameSource):
    """Link a mention found by ``parse()`` to the org owners of the accented name."""

    def __init__(self) -> None:
        super().__init__(
            name="org_folded_exact_name", evidence_for_names=evidence_for_unaccented
        )
