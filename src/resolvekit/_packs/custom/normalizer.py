"""Normalizers of the custom domain, for merging entities and for storing records."""

import re
import unicodedata

from resolvekit._core.linking import BaseNormalizer


class CustomNormalizer(BaseNormalizer):
    """Normalizer for the custom domain.

    Inherits all defaults from BaseNormalizer:
    - Names: NFKC, lowercase, collapse whitespace.
    - Codes: strip surrounding whitespace and preserve case. No system
      has its own casing rule.
    """


class CustomRecordNormalizer:
    """Gives the keys that names and codes of the user's records are stored under.

    Applies NFC, casefold and whitespace collapse, exactly as the query-time
    ``CUSTOM_NORMALIZATION_PROFILE`` in ``_packs/custom/pack.py`` does. NFKC would
    change characters such as ™ and ² that queries keep, so labels holding them
    could not be found.
    """

    _WHITESPACE = re.compile(r"\s+")

    def normalize_name(self, value: str) -> str:
        result = unicodedata.normalize("NFC", value)
        result = self._WHITESPACE.sub(" ", result).strip()
        return result.casefold()

    def normalize_code(self, system: str, value: str) -> str:
        return value.strip().casefold()
