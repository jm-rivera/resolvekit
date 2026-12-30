"""Public types.

The classes of the values that ResolveKit returns, and of the arguments that it
takes, for annotations and for classes of your own.

Example::

    from resolvekit.types import ResolutionStatus, BulkResult
"""

from resolvekit._core.api.cache import CacheInfo
from resolvekit._core.api.groups import Group, GroupList, Membership
from resolvekit._core.api.info import ResolverInfo
from resolvekit._core.api.modules import ModuleInfo
from resolvekit._core.api.output_view import OutputView
from resolvekit._core.errors import RecordProblem
from resolvekit._core.explain.events import EventType, TraceEvent
from resolvekit._core.explain.scorecard import (
    CandidateScorecard,
    PipelineTiming,
    Scorecard,
    Verbosity,
)
from resolvekit._core.explain.sink import LoggingTraceSink, TraceSink
from resolvekit._core.model import EntityRecord, ResolutionContext, ResolutionResult
from resolvekit._core.model.bulk_result import BulkResult, ResolutionSummary
from resolvekit._core.model.entity import CodeRecord, NameRecord, RelationRecord
from resolvekit._core.model.inspection import InspectionReport, InspectMatch
from resolvekit._core.model.query import NormalizedText
from resolvekit._core.model.result import (
    CandidateEvidenceSummary,
    CandidateSummary,
    MatchClass,
    MatchTier,
    ReasonCode,
    ResolutionStatus,
    SuggestionResult,
)
from resolvekit._core.store.sqlite import SQLiteTuning
from resolvekit._core.util.normalization import NormalizationProfile, TextNormalizer

__all__ = [
    "BulkResult",
    "CacheInfo",
    "CandidateEvidenceSummary",
    "CandidateScorecard",
    "CandidateSummary",
    "CodeRecord",
    "EntityRecord",
    "EventType",
    "Group",
    "GroupList",
    "InspectMatch",
    "InspectionReport",
    "LoggingTraceSink",
    "MatchClass",
    "MatchTier",
    "Membership",
    "ModuleInfo",
    "NameRecord",
    "NormalizationProfile",
    "NormalizedText",
    "OutputView",
    "PipelineTiming",
    "ReasonCode",
    "RecordProblem",
    "RelationRecord",
    "ResolutionContext",
    "ResolutionResult",
    "ResolutionStatus",
    "ResolutionSummary",
    "ResolverInfo",
    "SQLiteTuning",
    "Scorecard",
    "SuggestionResult",
    "TextNormalizer",
    "TraceEvent",
    "TraceSink",
    "Verbosity",
]
