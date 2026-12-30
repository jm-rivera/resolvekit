"""Shared components for domain packs.

This module provides reusable constraint and source implementations
that can be configured for domain-specific behavior.
"""

from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from resolvekit._shared.build import BaseDataPackBuilder
    from resolvekit._shared.constraints import (
        TemporalConstraint,
        TypeConstraint,
    )
    from resolvekit._shared.sources import (
        BM25ScoreTiers,
        FTSSource,
        FuzzySource,
        SymSpellSource,
    )
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit._shared.build": ["BaseDataPackBuilder"],
            "resolvekit._shared.constraints": [
                "TemporalConstraint",
                "TypeConstraint",
            ],
            "resolvekit._shared.sources": [
                "BM25ScoreTiers",
                "FTSSource",
                "FuzzySource",
                "SymSpellSource",
            ],
        },
        submodules=["build", "constraints", "sources"],
    )

__all__ = [
    "BM25ScoreTiers",
    "BaseDataPackBuilder",
    "FTSSource",
    "FuzzySource",
    "SymSpellSource",
    "TemporalConstraint",
    "TypeConstraint",
]
