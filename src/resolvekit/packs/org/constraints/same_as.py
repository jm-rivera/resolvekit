"""Collapse duplicate org records for one institution onto a single record."""

import json
from functools import cache
from importlib.resources import files

from resolvekit.core.engine import Constraint
from resolvekit.core.engine.tier_utils import (
    derive_candidate_match_tier,
    match_tier_rank,
)
from resolvekit.core.explain import TraceSink, emit_constraint_applied
from resolvekit.core.model import Candidate, MatchTier, Query, ResolutionContext
from resolvekit.core.store import EntityStore


@cache
def org_same_as() -> dict[str, tuple[str, ...]]:
    """Curated links from a duplicate org id to the ids that stand for it.

    Each pair joins a Data Commons record and an OECD agency or provider record
    for one institution and was checked by name. For most providers the kept
    record is the OECD provider, which carries the provider code. AIIB and EBRD
    give way to the OECD agency, which their acronyms reach, and to the provider,
    which their full names reach. The provider record of the Islamic Development
    Bank gives way to the Data Commons record instead, because it lacks the
    "IsDB" alias. "UN AGENCIES" and "Other Arab Agencies" have no pair, because
    they are reporting categories and name no institution.

    ``scripts/data_maintenance/propose_org_same_as.py`` proposes new pairs for
    review.
    """
    path = files("resolvekit.packs.org").joinpath("data/same_as.json")
    links: dict[str, str | list[str]] = json.loads(path.read_bytes())
    return {
        duplicate: (kept,) if isinstance(kept, str) else tuple(kept)
        for duplicate, kept in links.items()
    }


def _is_code_only(candidate: Candidate) -> bool:
    """Whether the query is the candidate's code and none of its names."""
    tiers = {evidence.match_tier for evidence in candidate.sources}
    return MatchTier.EXACT_CODE in tiers and MatchTier.EXACT_NAME not in tiers


def _name_strength(candidate: Candidate) -> int:
    """How well the query names the candidate, counting a code as a name."""
    return min(
        match_tier_rank(derive_candidate_match_tier(candidate)),
        match_tier_rank(MatchTier.EXACT_NAME),
    )


class OrgSameAsConstraint(Constraint):
    """Drop a candidate when the record it duplicates matches as well.

    The two records describe one institution, so keeping both makes the query
    ambiguous. The duplicate stays when the other record is only a weaker match.
    The bundled packs copy the names of a duplicate to the record that replaces
    it, but a pack built without that step can hold a name on the duplicate
    alone, and dropping the duplicate would lose the match. A candidate matched by its code
    alone also stays, so a DCID or OECD code typed directly still resolves to its
    own record.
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
        present = {c.entity_id: c for c in candidates}
        remaining = [
            c
            for c in candidates
            if _is_code_only(c)
            or not any(
                _name_strength(present[kept]) >= _name_strength(c)
                for kept in same_as.get(c.entity_id, ())
                if kept in present
            )
        ]
        if len(remaining) != len(candidates):
            emit_constraint_applied(
                trace,
                self.name,
                filtered=len(candidates) - len(remaining),
                remaining=len(remaining),
            )
        return remaining
