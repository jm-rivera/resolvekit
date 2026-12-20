"""Geo-specific normalizer for entity deduplication."""

from resolvekit.core.linking import BaseNormalizer


class GeoNormalizer(BaseNormalizer):
    """Normalizer for geo domain entities.

    - Names: NFKC, lowercase, preserve diacritics, collapse whitespace
    - Codes: casefold (ISO codes stored lowercase; dcid stored lowercase)
    """

    def _normalize_code_extra(self, system: str, value: str) -> str:
        # Keep the canonical padded display value, but use the same search
        # key for countryNumericCode (4) and countryNumeric3Code (004).
        if system == "iso_numeric" and value.isdecimal():
            return value.lstrip("0") or "0"
        return value
