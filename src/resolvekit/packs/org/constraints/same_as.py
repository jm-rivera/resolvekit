"""Collapse duplicate org records for one institution onto a single record."""

import json
from functools import cache
from importlib.resources import files

from resolvekit.core.engine import Constraint
from resolvekit.core.explain import TraceSink, emit_constraint_applied
from resolvekit.core.model import Candidate, MatchTier, Query, ResolutionContext
from resolvekit.core.store import EntityStore


@cache
def org_same_as() -> dict[str, str]:
    """Curated links from a duplicate org id to the id that stands for both.

    Each pair joins a Data Commons record and an OECD agency or provider record
    for one institution and was checked by name. The value is the record that
    every common query for the institution reaches: the OECD agency for AIIB
    and EBRD, and the Data Commons record for the Islamic Development Bank,
    whose OECD provider record lacks the "IsDB" alias.
    ``scripts/data_maintenance/propose_org_same_as.py`` proposes new pairs for
    review.
    """
    path = files("resolvekit.packs.org").joinpath("data/same_as.json")
    return json.loads(path.read_bytes())


class OrgSameAsConstraint(Constraint):
    """Drop a candidate when the record it duplicates is also a candidate.

    The two records describe one institution, so keeping both makes the query
    ambiguous. A candidate matched by exact code keeps its place, so a DCID or
    OECD code typed directly still resolves to its own record.
    """

    @property
    def name(self) -> str:
        return "org_same_as_constraint"

    def retrieval_scope(self, context: ResolutionContext) -> bool:
        # A candidate leaves only when the record that replaces it stays, so
        # sources can still stop early.
        return False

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
