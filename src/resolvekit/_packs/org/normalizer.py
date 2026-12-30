"""Org-specific normalizer for entity deduplication."""

from resolvekit._core.linking import BaseNormalizer
from resolvekit._core.util.name_words import without_legal_form

# Columns of the caller's records with these names are read as codes.
ORG_CODE_COLUMNS = frozenset({"dcid", "lei", "duns", "permid", "ticker"})


class OrgNormalizer(BaseNormalizer):
    """Normalizer for org domain entities.

    - Names: NFKC, lowercase, strip the legal form, collapse whitespace
    - Codes: casefold, so LEI and ticker are stored in lowercase. DUNS loses its dashes
    """

    def normalize_name(self, value: str) -> str:
        """Normalize an organization name, without its legal form."""
        return without_legal_form(super().normalize_name(value))

    def _normalize_code_extra(self, system: str, value: str) -> str:
        """Strip dashes from DUNS codes."""
        if system == "duns":
            return value.replace("-", "")
        return value
