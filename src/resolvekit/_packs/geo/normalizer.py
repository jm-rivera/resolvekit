"""Geo-specific normalizer for entity deduplication."""

from resolvekit._core.linking import BaseNormalizer
from resolvekit._core.linking.exact_code import THREE_DIGIT_SYSTEMS

# Columns of the caller's records with these names are read as codes.
GEO_CODE_COLUMNS = frozenset({"dcid", "iso3", "iso2", "geonameid"})


class GeoNormalizer(BaseNormalizer):
    """Normalizer for geo domain entities.

    - Names: NFKC, lowercase, preserve diacritics, collapse whitespace
    - Codes: casefold (ISO codes stored lowercase; dcid stored lowercase)
    """

    def _normalize_code_extra(self, system: str, value: str) -> str:
        # Keep the canonical padded display value, but use the same search
        # key for countryNumericCode (4) and countryNumeric3Code (004).
        if system in THREE_DIGIT_SYSTEMS and value.isdecimal():
            return value.lstrip("0") or "0"
        return value
