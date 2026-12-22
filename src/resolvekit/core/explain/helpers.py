"""Trace emission helpers that keep discarded payloads off the query path."""

from __future__ import annotations

import traceback
from typing import TYPE_CHECKING, Any

from resolvekit.core.explain.events import EventType, TraceEvent
from resolvekit.core.explain.sink import NullTraceSink, TraceSink

if TYPE_CHECKING:
    from collections.abc import Sequence

    from resolvekit.core.model.candidate import CandidateEvidence
    from resolvekit.core.model.result import ReasonCode, ResolutionStatus


def trace_enabled(trace: TraceSink) -> bool:
    """Only the built-in discard sink guarantees that no one observes events."""
    return type(trace) is not NullTraceSink


def emit_decision(
    trace: TraceSink,
    status: ResolutionStatus,
    *,
    reason: ReasonCode | None = None,
    trigger: str | None = None,
) -> None:
    """Emit the status and any branch-specific decision metadata."""
    if not trace_enabled(trace):
        return
    data = {"status": status.value}
    if reason is not None:
        data["reason"] = reason.value
    if trigger is not None:
        data["trigger"] = trigger
    trace.emit(TraceEvent(event_type=EventType.DECIDED, data=data))


def emit_pipeline_error(trace: TraceSink, error: Exception) -> None:
    """Capture a caught exception only when its diagnostic will be used."""
    if not trace_enabled(trace):
        return
    trace.emit(
        TraceEvent(
            event_type=EventType.ERROR,
            data={
                "error": str(error),
                "error_type": type(error).__name__,
                "traceback": traceback.format_exc(),
            },
        )
    )


def emit_candidate_evidence(
    trace: TraceSink,
    source: str,
    evidence: Sequence[CandidateEvidence],
    *,
    query: str | None = None,
    **extra: Any,
) -> None:
    """Trace generated candidates without enumerating their IDs on the null sink."""
    if trace_enabled(trace):
        emit_candidates_generated(
            trace,
            source,
            len(evidence),
            entity_ids=[item.entity_id for item in evidence],
            query=query,
            **extra,
        )


def emit_candidates_generated(
    trace: TraceSink,
    source: str,
    count: int,
    *,
    entity_ids: list[str] | None = None,
    query: str | None = None,
    **extra: Any,
) -> None:
    """Emit CANDIDATES_GENERATED event.

    Args:
        trace: Trace sink to emit to
        source: Name of the source generating candidates
        count: Number of candidates/evidence generated
        entity_ids: Optional list of entity IDs generated
        query: Optional normalized query text
        **extra: Additional data fields to include
    """
    if not trace_enabled(trace):
        return
    data: dict[str, Any] = {"count": count, **extra}
    if entity_ids is not None:
        data["entity_ids"] = entity_ids
    if query is not None:
        data["query"] = query
    trace.emit(
        TraceEvent(event_type=EventType.CANDIDATES_GENERATED, source=source, data=data)
    )


def emit_constraint_applied(
    trace: TraceSink,
    source: str,
    *,
    checked: int | None = None,
    filtered: int | None = None,
    remaining: int | None = None,
    **extra: Any,
) -> None:
    """Emit CONSTRAINT_APPLIED event.

    Args:
        trace: Trace sink to emit to
        source: Name of the constraint
        checked: Number of candidates checked
        filtered: Number of candidates filtered out
        remaining: Number of candidates remaining after filter
        **extra: Additional data fields to include
    """
    if not trace_enabled(trace):
        return
    data: dict[str, Any] = {**extra}
    if checked is not None:
        data["checked"] = checked
    if filtered is not None:
        data["filtered"] = filtered
    if remaining is not None:
        data["remaining"] = remaining
    trace.emit(
        TraceEvent(event_type=EventType.CONSTRAINT_APPLIED, source=source, data=data)
    )


def emit_features_extracted(
    trace: TraceSink,
    source: str,
    entity_id: str,
    **extra: Any,
) -> None:
    """Emit FEATURES_EXTRACTED event.

    Args:
        trace: Trace sink to emit to
        source: Name of the feature extractor
        entity_id: ID of the entity whose features were extracted
        **extra: Additional data fields to include
    """
    if not trace_enabled(trace):
        return
    trace.emit(
        TraceEvent(
            event_type=EventType.FEATURES_EXTRACTED,
            source=source,
            data={"entity_id": entity_id, **extra},
        )
    )
