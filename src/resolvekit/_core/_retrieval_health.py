"""Carry recoverable retrieval failures through one pipeline decision."""

from contextvars import ContextVar
from dataclasses import dataclass

from resolvekit._core.model.result import ReasonCode


@dataclass(frozen=True, slots=True)
class RetrievalFailures:
    """What failed during one search.

    Attributes:
        reasons: Each kind of failure once, in order.
        error: The first exception behind them, if one is known.
    """

    reasons: tuple[ReasonCode, ...] = ()
    error: Exception | None = None


NO_FAILURES = RetrievalFailures()

# Inactive outside a resolution pipeline. An immutable value keeps copies of the
# context independent when a caller nests a resolution or spawns an async task.
retrieval_failures: ContextVar[RetrievalFailures | None] = ContextVar(
    "retrieval_failures", default=None
)


def record_retrieval_failure(
    reason: ReasonCode = ReasonCode.INTERNAL_ERROR, *, error: Exception | None = None
) -> None:
    """Record lost evidence while the caller keeps its fallback."""
    current = retrieval_failures.get()
    if current is None:
        return
    reasons = current.reasons
    if reason not in reasons:
        reasons = (*reasons, reason)
    retrieval_failures.set(RetrievalFailures(reasons, current.error or error))
