"""Labelled resolution evaluation and directed release checks."""

from resolvekit.evals._dataset import Dataset
from resolvekit.evals._execution.custom import EvaluationCase, Evaluator
from resolvekit.evals._inputs.collections import ParseCase, Span, SuggestCase
from resolvekit.evals._inputs.resolution import (
    Ambiguous,
    Blocked,
    Case,
    InvalidInput,
    NoMatch,
    Resolved,
)
from resolvekit.evals._results.comparison import (
    Change,
    Comparison,
    Slice,
    SliceGroup,
    Slices,
)
from resolvekit.evals._results.metrics import (
    ParseMetrics,
    PrecisionRecall,
    ProbabilityMetrics,
    SuccessAt,
    SuggestMetrics,
)
from resolvekit.evals._results.report import (
    CapabilityUse,
    CheckResult,
    Contract,
    EvaluationError,
    IncompleteEvidenceError,
    Metrics,
    Observation,
    QualityError,
    Report,
    Row,
    SpanObservation,
    Status,
    SuggestionObservation,
)

__all__ = [
    "Ambiguous",
    "Blocked",
    "CapabilityUse",
    "Case",
    "Change",
    "CheckResult",
    "Comparison",
    "Contract",
    "Dataset",
    "EvaluationCase",
    "EvaluationError",
    "Evaluator",
    "IncompleteEvidenceError",
    "InvalidInput",
    "Metrics",
    "NoMatch",
    "Observation",
    "ParseCase",
    "ParseMetrics",
    "PrecisionRecall",
    "ProbabilityMetrics",
    "QualityError",
    "Report",
    "Resolved",
    "Row",
    "Slice",
    "SliceGroup",
    "Slices",
    "Span",
    "SpanObservation",
    "Status",
    "SuccessAt",
    "SuggestCase",
    "SuggestMetrics",
    "SuggestionObservation",
]
