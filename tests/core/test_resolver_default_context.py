"""Pin the frozen contract of ``_DEFAULT_CONTEXT``.

``Resolver._resolve_inner`` passes one shared ``ResolutionContext`` when the
caller passes ``context=None``, and the query cache reuses its default key.
Mutating it would poison cache entries across calls. ``resolver.py`` asserts the
frozen config at import. This test also checks that mutation raises, wherever
``_DEFAULT_CONTEXT`` is defined.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from resolvekit.core.api.resolver import _DEFAULT_CONTEXT
from resolvekit.core.model import ResolutionContext


class TestDefaultContextFrozenContract:
    def test_resolution_context_is_frozen(self) -> None:
        assert ResolutionContext.model_config.get("frozen") is True

    def test_default_context_mutation_raises(self) -> None:
        # Pydantic v2 raises ValidationError on assignment to a frozen model.
        with pytest.raises((ValidationError, TypeError)):
            _DEFAULT_CONTEXT.entity_types = frozenset({"geo.country"})  # type: ignore[misc]
