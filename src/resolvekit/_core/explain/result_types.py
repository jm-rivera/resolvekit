"""Explained-resolution result type."""

from typing import NamedTuple

from resolvekit._core.explain.scorecard import Scorecard
from resolvekit._core.model.result import ResolutionResult


class ExplainedResolution(NamedTuple):
    """Resolution result paired with its explanatory scorecard."""

    result: ResolutionResult
    scorecard: Scorecard

    def __repr__(self) -> str:
        status = self.result.status.value
        entity = self.result.entity_id or "(no match)"
        score_str = f", score={self.result.score:.2f}" if self.result.score else ""
        alts = len(self.scorecard.alternatives)
        return (
            f"ExplainedResolution(status={status!r}, entity={entity!r}"
            f"{score_str}, alternatives={alts})"
        )
