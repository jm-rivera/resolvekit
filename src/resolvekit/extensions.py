"""Low-level names for code that works with the matching pipeline.

To add your own matching, use :class:`resolvekit.capabilities.Capability`. It is the
supported extension point.

This module has no stability guarantee. The built-in domains also use parts that
it does not export. These names may change or be removed in any release:
``CandidateEvidence``, ``CandidateSource``, ``Constraint``, ``ConstraintRole``,
``EntityStore``, ``FeatureExtractor``, ``FeatureVector``, ``FeaturesV1``,
``GenerationContext``, ``Scorer``, ``SourcePhase`` and ``TraceSink``.

``EntityRecord`` and ``MatchTier`` are the public types that
:mod:`resolvekit.types` exports.
"""

from resolvekit.core.engine.interfaces import (
    CandidateSource,
    Constraint,
    FeatureExtractor,
    Scorer,
    SourcePhase,
)
from resolvekit.core.explain.sink import TraceSink
from resolvekit.core.model import (
    CandidateEvidence,
    FeaturesV1,
    FeatureVector,
    GenerationContext,
)
from resolvekit.core.model.candidate import ConstraintRole
from resolvekit.core.model.entity import EntityRecord
from resolvekit.core.model.result import MatchTier
from resolvekit.core.store.interface import EntityStore

__all__ = [
    "CandidateEvidence",
    "CandidateSource",
    "Constraint",
    "ConstraintRole",
    "EntityRecord",
    "EntityStore",
    "FeatureExtractor",
    "FeatureVector",
    "FeaturesV1",
    "GenerationContext",
    "MatchTier",
    "Scorer",
    "SourcePhase",
    "TraceSink",
]
