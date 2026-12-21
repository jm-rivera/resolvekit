"""Collapse Data Commons org records onto the OECD agency for the same institution."""

import json
from functools import cache
from importlib.resources import files

from resolvekit.core.engine import Constraint
from resolvekit.core.explain import TraceSink, emit_constraint_applied
from resolvekit.core.model import Candidate, MatchTier, Query, ResolutionContext
from resolvekit.core.store import EntityStore


@cache
def org_same_as() -> dict[str, str]:
    """Curated links from a Data Commons org id to its OECD agency id.

    Each pair was checked by name. ``scripts/data_maintenance/propose_org_same_as.py``
    proposes new pairs for review.
    """
    path = files("resolvekit.packs.org").joinpath("data/same_as.json")
    return json.loads(path.read_bytes())


class OrgSameAsConstraint(Constraint):
    """Drop a Data Commons candidate when its linked OECD agency is also a candidate.

    The two records describe one institution, so keeping both makes the query
    ambiguous. A candidate matched by exact code keeps its place, so a DCID
    typed directly still resolves to the Data Commons record.
    """

    @property
    def name(self) -> str:
        return "org_same_as_constraint"

    def apply(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        store: EntityStore,
        trace: TraceSink,
    ) -> list[Candidate]:
        if len(candidates) < 2:
            return candidates
        same_as = org_same_as()
        present = {c.entity_id for c in candidates}
        remaining = [
            c
            for c in candidates
            if same_as.get(c.entity_id) not in present
            or any(e.match_tier == MatchTier.EXACT_CODE for e in c.sources)
        ]
        if len(remaining) != len(candidates):
            emit_constraint_applied(
                trace,
                self.name,
                filtered=len(candidates) - len(remaining),
                remaining=len(remaining),
            )
        return remaining
