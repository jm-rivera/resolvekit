"""Drop countries that are only close to the name of a place."""

from typing import override

from resolvekit._core.engine import Constraint
from resolvekit._core.engine.tier_utils import is_literal_exact
from resolvekit._core.explain import TraceSink, emit_constraint_applied
from resolvekit._core.model import Candidate, Query, ResolutionContext
from resolvekit._core.store import EntityStore


class GeoSimilarCountryConstraint(Constraint):
    """Drop similar countries when the text is the name or code of a place.

    A country ranks above the places, so it would beat those that share the name:
    "Lagos" is one letter from Laos.
    """

    @property
    def name(self) -> str:
        return "geo_similar_country_constraint"

    @override
    def retrieval_scope(self, context: ResolutionContext) -> bool:
        # A country leaves only when a place with the name stays, so sources can
        # still stop early.
        return False

    def apply(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        store: EntityStore,
        trace: TraceSink,
    ) -> list[Candidate]:
        similar = {c.entity_id for c in candidates if not is_literal_exact(c)}
        if not similar or len(similar) == len(candidates):
            return candidates
        types = store.entity_types_by_id(similar)
        remaining = [c for c in candidates if types.get(c.entity_id) != "geo.country"]
        if len(remaining) != len(candidates):
            emit_constraint_applied(
                trace,
                self.name,
                filtered=len(candidates) - len(remaining),
                remaining=len(remaining),
            )
        return remaining
