"""Country relevance soft constraint for org entities."""

from resolvekit._core.engine import Constraint
from resolvekit._core.explain import TraceSink, emit_constraint_applied
from resolvekit._core.explain.helpers import trace_enabled
from resolvekit._core.model import (
    Candidate,
    ConstraintOutcome,
    ConstraintRole,
    Query,
    ResolutionContext,
    Severity,
)
from resolvekit._core.store import EntityStore
from resolvekit._core.util.iso_codes import iso3_to_iso2, iso_code_of


class CountryRelevanceConstraint(Constraint):
    """Soft constraint boosting orgs matching hint country.

    Unlike GeoPack containment (hard), org country relevance is
    a soft signal, because orgs can operate globally.

    Example: Searching "Red Cross" with ``country="CH"`` should
    boost "ICRC" but not exclude "American Red Cross".
    """

    context_keys = frozenset({"country"})

    @property
    def name(self) -> str:
        return "org_country_relevance"

    def retrieval_scope(self, context: ResolutionContext) -> bool:
        return False

    def apply(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        store: EntityStore,
        trace: TraceSink,
    ) -> list[Candidate]:
        if not context.country:
            return candidates

        hint_code = iso_code_of(context.country)
        if len(hint_code) == 3:
            hint_code = iso3_to_iso2(hint_code) or hint_code
        hint_countries = {hint_code}
        entity_ids = [c.entity_id for c in candidates]
        entities = store.bulk_get_entities(entity_ids)

        for candidate in candidates:
            entity = entities.get(candidate.entity_id)

            matched = bool(
                entity
                and entity.country_code
                and entity.country_code.upper() in hint_countries
            )

            candidate.constraint_outcomes.append(
                ConstraintOutcome(
                    constraint_name=self.name,
                    passed=matched,
                    severity=Severity.SOFT,
                    reason=None if matched else "Country mismatch",
                    role=ConstraintRole.COUNTRY_SCOPE,
                )
            )

        if trace_enabled(trace):
            emit_constraint_applied(
                trace,
                self.name,
                checked=len(candidates),
                hint_countries=list(hint_countries),
            )

        return candidates  # Soft constraint, never filters
