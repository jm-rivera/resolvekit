"""Build DataPacks for domains that use the generic matching rules."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from pathlib import Path

from resolvekit.shared.build.base_builder import BaseDataPackBuilder


class _CustomBuildNormalizer:
    """Build-time normalizer for the generic pack.

    Applies NFC, casefold and whitespace collapse, exactly as the query-time
    ``CUSTOM_NORMALIZATION_PROFILE`` in ``packs/custom/pack.py`` does. NFKC would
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


class GenericDataPackBuilder(BaseDataPackBuilder):
    """Builds DataPack artifacts for the generic pack."""

    DOMAIN_PACK_ID = "custom"
    FEATURE_SCHEMA_VERSION = "custom.features.v1"

    def set_base_modules(self, base_paths: Sequence[str | Path]) -> None:
        """Set base modules for build-time entity linking.

        Args:
            base_paths: Paths to datapack directories in the base composition.
        """
        from resolvekit.core.linking.base_linker import BaseLinker

        self._open_base_stores(base_paths)
        self._linker = BaseLinker()
        self._normalizer = _CustomBuildNormalizer()
