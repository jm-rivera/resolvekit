"""Build the candidate sources that a pack runs for the selected matching."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit._core.engine.interfaces import CandidateSource
    from resolvekit.capabilities._compiler import DomainPlan, Matching

type Stage = tuple[Matching, Callable[[], Iterable[CandidateSource]]]


def select_sources(
    stages: Sequence[Stage], plan: DomainPlan | None
) -> list[CandidateSource]:
    """Build the sources of the selected stages, in the order the pack lists them.

    Args:
        stages: Each matching capability with a function that builds its sources.
            A capability can appear more than once.
        plan: The selection, or None to build every stage.
    """
    return [
        source
        for matching, build in stages
        if plan is None or plan.includes(matching)
        for source in build()
    ]
