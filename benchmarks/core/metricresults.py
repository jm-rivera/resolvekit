"""Typed metric result dataclasses.

Field declaration order sets the key order of the JSON that
``dataclasses.asdict`` produces, so do not reorder fields.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass


@dataclass(frozen=True)
class AccuracyResult:
    """Return type of ``accuracy_metrics``."""

    overall: float
    by_capability: dict[str, float]
    by_language: dict[str, float]
    by_difficulty: dict[str, float]
    by_entity_type: dict[str, float]
    wrong_match_rate: float
    abstention_precision: float
    abstention_recall: float
    error_rate: float
    row_count: int
    # Disjoint counts of row outcomes. None when a report does not record them.
    correct_single: int | None = None
    correct_abstention: int | None = None
    credited_ambiguous: int | None = None
    wrong_single: int | None = None
    errors: int | None = None
    # Wilson 95% CI on overall accuracy; None when row_count == 0.
    accuracy_ci_low: float | None = None
    accuracy_ci_high: float | None = None
    # Total rows per entity_type. Empty when a report does not record them.
    by_entity_type_n: dict[str, int] = dataclasses.field(default_factory=dict)
    # Wrong matches / total rows, per entity_type. Empty when not recorded.
    by_entity_type_wrong_match: dict[str, float] = dataclasses.field(
        default_factory=dict
    )


@dataclass(frozen=True)
class LatencyResult:
    """Return type of ``latency_metrics``."""

    p50: float
    p95: float | None
    p99: float | None
    mean: float
    min: float
    max: float
    # Number of observations used; p95/p99 are None when sample_count < 20.
    sample_count: int = 0


@dataclass(frozen=True)
class ReliabilityBin:
    """One calibration bin in the reliability diagram."""

    lower: float
    upper: float
    count: int
    mean_confidence: float
    observed_accuracy: float


@dataclass(frozen=True)
class CalibrationResult:
    """Return type of ``calibration_metrics``."""

    n_with_confidence: int
    ece: float | None
    brier: float | None
    reliability_bins: tuple[ReliabilityBin, ...]


@dataclass(frozen=True)
class ToolMetrics:
    """Per-(tool, dataset) aggregated metrics assembled by ``_run_combo``."""

    accuracy: AccuracyResult
    ambiguity_recall: float
    latency_ms: LatencyResult
    throughput_qps: float
    effective_warmup: int
    cold_start_ms: float | None
    peak_rss_mb: float | None
    wheel_size_mb: float | None
    data_size_mb: float | None
    calibration: CalibrationResult | None
    catalogue_fingerprint: str | None = None
