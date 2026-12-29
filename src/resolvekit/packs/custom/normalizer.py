"""Custom-domain normalizer.

Build and query time both use it, so they agree. It keeps code casing, because
custom packs have no fixed catalogue.
"""

from resolvekit.core.linking import BaseNormalizer


class CustomNormalizer(BaseNormalizer):
    """Normalizer for the custom domain.

    Inherits all defaults from BaseNormalizer:
    - Names: NFKC, lowercase, collapse whitespace.
    - Codes: strip surrounding whitespace and preserve case. No system
      has its own casing rule.
    """
