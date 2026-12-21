"""Preserve direct ID access while preferring active name matches."""

import json
from functools import cache
from importlib.resources import files

from resolvekit.core.engine import Constraint
from resolvekit.core.explain import TraceSink, emit_constraint_applied
from resolvekit.core.model import Candidate, MatchTier, Query, ResolutionContext
from resolvekit.core.store import EntityStore


@cache
def name_redirects() -> dict[str, str]:
    """Wikidata redirects whose two records share an exact admin name."""
    path = files("resolvekit.packs.geo").joinpath("data/name_redirects.json")
    return json.loads(path.read_bytes())


def prefer_active(context: ResolutionContext) -> bool:
    return not (
        context.parent_ids
        or context.country
        or context.as_of
        or context.attributes
        or context.languages
    )


class GeoRedirectConstraint(Constraint):
    """FTS and spelling sources can bring a retired exact-name hit back."""

    @property
    def name(self) -> str:
        return "geo_redirect_constraint"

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
        if len(candidates) < 2 or not prefer_active(context):
            return candidates
        redirects = name_redirects()
        if not any(c.entity_id in redirects for c in candidates):
            return candidates
        exact = {
            c.entity_id
            for c in candidates
            if any(e.match_tier == MatchTier.EXACT_NAME for e in c.sources)
        }
        remaining = [
            c
            for c in candidates
            if redirects.get(c.entity_id) not in exact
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
