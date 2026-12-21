"""Carry recoverable retrieval failures through one pipeline decision."""

from contextvars import ContextVar

from resolvekit.core.model.result import ReasonCode

# Inactive outside a resolution pipeline. A tuple keeps copies of the context
# independent when a caller nests a resolution or spawns an async task.
retrieval_failures: ContextVar[tuple[ReasonCode, ...] | None] = ContextVar(
    "retrieval_failures", default=None
)


def record_retrieval_failure(reason: ReasonCode = ReasonCode.INTERNAL_ERROR) -> None:
    """Record lost evidence while retaining a caller's graceful fallback."""
    current = retrieval_failures.get()
    if current is not None and reason not in current:
        retrieval_failures.set((*current, reason))
