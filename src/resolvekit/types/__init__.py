"""Stable public type exports.

Enumerations and named types that users need to annotate their own code or
pass as arguments.  Import from here rather than from internal paths.

Example::

    from resolvekit.types import ResolutionStatus, BulkResult
"""

from resolvekit.core.api.cache import CacheInfo
from resolvekit.core.api.groups import Group, GroupList, Membership
from resolvekit.core.api.info import ResolverInfo
from resolvekit.core.api.modules import ModuleInfo
from resolvekit.core.errors import RecordProblem
from resolvekit.core.explain.scorecard import Scorecard, Verbosity
from resolvekit.core.explain.sink import LoggingTraceSink
from resolvekit.core.model import EntityRecord, ResolutionContext, ResolutionResult
from resolvekit.core.model.bulk_result import BulkResult
from resolvekit.core.model.inspection import InspectionReport, InspectMatch
from resolvekit.core.model.result import (
    CandidateSummary,
    MatchTier,
    ReasonCode,
    RefinementHint,
    ResolutionStatus,
)
from resolvekit.core.store.sqlite import SQLiteTuning

__all__ = [
    "BulkResult",
    "CacheInfo",
    "CandidateSummary",
    "EntityRecord",
    "Group",
    "GroupList",
    "InspectMatch",
    "InspectionReport",
    "LoggingTraceSink",
    "MatchTier",
    "Membership",
    "ModuleInfo",
    "ReasonCode",
    "RecordProblem",
    "RefinementHint",
    "ResolutionContext",
    "ResolutionResult",
    "ResolutionStatus",
    "ResolverInfo",
    "SQLiteTuning",
    "Scorecard",
    "Verbosity",
]
