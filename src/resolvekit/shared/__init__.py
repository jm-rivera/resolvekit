"""Shared components for domain packs.

This module provides reusable constraint and source implementations
that can be configured for domain-specific behavior.
"""

from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from resolvekit.shared.build import BaseDataPackBuilder
    from resolvekit.shared.constraints import (
        TemporalConstraint,
        TypeConstraint,
        temporal_constraint,
        type_constraint,
    )
    from resolvekit.shared.sources import (
        BM25ScoreTiers,
        FTSSource,
        FuzzySource,
        SymSpellSource,
    )
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit.shared.build": ["BaseDataPackBuilder"],
            "resolvekit.shared.constraints": [
                "TemporalConstraint",
                "TypeConstraint",
                "temporal_constraint",
                "type_constraint",
            ],
            "resolvekit.shared.sources": [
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
    "temporal_constraint",
    "type_constraint",
]
