"""Trace emission helpers that keep discarded payloads off the query path."""

from __future__ import annotations

import traceback
from typing import TYPE_CHECKING, Any

from resolvekit._core.explain.events import EventType, TraceEvent
from resolvekit._core.explain.sink import NullTraceSink, TraceSink

if TYPE_CHECKING:
    from collections.abc import Iterable


def trace_enabled(trace: TraceSink) -> bool:
    """Only the built-in discard sink guarantees that no one observes events."""
    return type(trace) is not NullTraceSink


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


def emit_note(trace: TraceSink, source: str, note: str) -> None:
    """Emit a note for ``explain()`` on a text that *source* left alone."""
    trace.emit(
        TraceEvent(
            event_type=EventType.NOTE,
            source=source,
            data={"note": note},
        )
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


def filter_rules(events: Iterable[TraceEvent], *, removed: str) -> list[str]:
    """Say which filters took something out, as one sentence, or as none.

    Args:
        events: The events of the search.
        removed: What the filters took out, such as ``"candidates"``.
    """
    removing = [
        event
        for event in events
        if event.event_type is EventType.CONSTRAINT_APPLIED
        and event.source is not None
        and event.data.get("filtered")
    ]
    names = dict.fromkeys(event.source for event in removing if event.source)
    if not names:
        return []
    noun = "filter" if len(names) == 1 else "filters"
    rule = f"The {noun} {' and '.join(names)} removed {removed}."
    details = dict.fromkeys(event.data.get("detail") for event in removing)
    return [" ".join([rule, *filter(None, details)])]


def source_notes(events: Iterable[TraceEvent]) -> list[str]:
    """Return what the sources say of a text that they left alone, each once."""
    notes = (event.data.get("note") for event in events)
    return list(dict.fromkeys(note for note in notes if note))
