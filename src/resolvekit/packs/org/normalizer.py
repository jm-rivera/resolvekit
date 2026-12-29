"""Org-specific normalizer for entity deduplication."""

from resolvekit.core.linking import BaseNormalizer
from resolvekit.core.util.name_words import LEGAL_SUFFIX


class OrgNormalizer(BaseNormalizer):
    """Normalizer for org domain entities.

    - Names: NFKC, lowercase, strip legal suffixes, collapse whitespace
    - Codes: casefold (LEI/ticker stored lowercase); DUNS also strips dashes
    """

    def normalize_name(self, value: str) -> str:
        """Normalize an organization name, stripping legal suffixes."""
        result = super().normalize_name(value)
        # Strip legal suffixes after base normalization
        return LEGAL_SUFFIX.sub("", result).strip()

    def _normalize_code_extra(self, system: str, value: str) -> str:
        """Strip dashes from DUNS codes."""
        if system == "duns":
            return value.replace("-", "")
        return value
