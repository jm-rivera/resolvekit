"""Link overlay rows to base entities, and normalize values for merging."""

from resolvekit._core.linking.base_linker import BaseLinker
from resolvekit._core.linking.base_normalizer import BaseNormalizer
from resolvekit._core.linking.linker import Linker, LinkResult
from resolvekit._core.linking.normalizer import Normalizer

__all__ = [
    "BaseLinker",
    "BaseNormalizer",
    "LinkResult",
    "Linker",
    "Normalizer",
]
