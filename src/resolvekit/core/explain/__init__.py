"""Trace and explanation system."""

from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from resolvekit.core.explain.events import EventType, TraceEvent
    from resolvekit.core.explain.helpers import (
        emit_candidates_generated,
        emit_constraint_applied,
        emit_features_extracted,
    )
    from resolvekit.core.explain.protocol import Explainer
    from resolvekit.core.explain.renderers import (
        JSONRenderer,
        MarkdownRenderer,
        ScorecardRenderer,
        TextRenderer,
        get_renderer,
    )
    from resolvekit.core.explain.result_types import ExplainedResolution
    from resolvekit.core.explain.scorecard import (
        CandidateScorecard,
        ConstraintSummary,
        PipelineTiming,
        Scorecard,
        ScorecardBuilder,
        SourceContribution,
        Verbosity,
    )
    from resolvekit.core.explain.sink import (
        LoggingTraceSink,
        MemoryTraceSink,
        NullTraceSink,
        TraceSink,
    )
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit.core.explain.events": ["EventType", "TraceEvent"],
            "resolvekit.core.explain.helpers": [
                "emit_candidates_generated",
                "emit_constraint_applied",
                "emit_features_extracted",
            ],
            "resolvekit.core.explain.protocol": ["Explainer"],
            "resolvekit.core.explain.renderers": [
                "JSONRenderer",
                "MarkdownRenderer",
                "ScorecardRenderer",
                "TextRenderer",
                "get_renderer",
            ],
            "resolvekit.core.explain.result_types": ["ExplainedResolution"],
            "resolvekit.core.explain.scorecard": [
                "CandidateScorecard",
                "ConstraintSummary",
                "PipelineTiming",
                "Scorecard",
                "ScorecardBuilder",
                "SourceContribution",
                "Verbosity",
            ],
            "resolvekit.core.explain.sink": [
                "LoggingTraceSink",
                "MemoryTraceSink",
                "NullTraceSink",
                "TraceSink",
            ],
        },
        submodules=[
            "events",
            "feature_text",
            "helpers",
            "protocol",
            "renderers",
            "result_types",
            "scorecard",
            "sink",
        ],
    )

__all__ = [
    "CandidateScorecard",
    "ConstraintSummary",
    "EventType",
    "ExplainedResolution",
    "Explainer",
    "JSONRenderer",
    "LoggingTraceSink",
    "MarkdownRenderer",
    "MemoryTraceSink",
    "NullTraceSink",
    "PipelineTiming",
    "Scorecard",
    "ScorecardBuilder",
    "ScorecardRenderer",
    "SourceContribution",
    "TextRenderer",
    "TraceEvent",
    "TraceSink",
    "Verbosity",
    "emit_candidates_generated",
    "emit_constraint_applied",
    "emit_features_extracted",
    "get_renderer",
]
