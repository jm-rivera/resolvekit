"""Core model types for ResolveKit.

This module exports all the core data types used throughout the system.
Import from here rather than from individual modules.
"""

from resolvekit._core.model.bulk_result import BulkResult, ResolutionSummary
from resolvekit._core.model.candidate import (
    Candidate,
    CandidateEvidence,
    ConstraintOutcome,
    ConstraintRole,
    FeatureVector,
    RetrievalSummary,
    ScoreSummary,
    Severity,
)
from resolvekit._core.model.entity import (
    CodeRecord,
    EntityRecord,
    NameRecord,
    RelationRecord,
)
from resolvekit._core.model.features import FeaturesV1
from resolvekit._core.model.generation import GenerationContext
from resolvekit._core.model.inspection import InspectionReport, InspectMatch
from resolvekit._core.model.query import (
    NormalizedText,
    Query,
    ResolutionContext,
)
from resolvekit._core.model.result import (
    CandidateEvidenceSummary,
    CandidateSummary,
    MatchClass,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
    SuggestionResult,
)

__all__ = [
    "IGNORE",
    "BulkResult",
    "Candidate",
    "CandidateEvidence",
    "CandidateEvidenceSummary",
    "CandidateSummary",
    "CodeRecord",
    "ConstraintOutcome",
    "ConstraintRole",
    "EntityRecord",
    "FeatureVector",
    "FeaturesV1",
    "GenerationContext",
    "InspectMatch",
    "InspectionReport",
    "MatchClass",
    "MatchTier",
    "NameRecord",
    "NormalizedText",
    "Query",
    "ReasonCode",
    "RelationRecord",
    "ResolutionContext",
    "ResolutionResult",
    "ResolutionStatus",
    "ResolutionSummary",
    "RetrievalSummary",
    "ScoreSummary",
    "Severity",
    "SuggestionResult",
]
