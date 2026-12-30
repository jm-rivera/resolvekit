"""Parent organization constraint."""

from resolvekit._core.engine import Constraint
from resolvekit._core.explain import TraceSink, emit_constraint_applied
from resolvekit._core.model import (
    Candidate,
    ConstraintOutcome,
    ConstraintRole,
    Query,
    ResolutionContext,
    Severity,
)
from resolvekit._core.store import EntityStore


class ParentOrgConstraint(Constraint):
    """Record whether each candidate belongs to a parent organization in the context.

    Soft constraint: every candidate is kept.
    """

    context_keys = frozenset({"parent_ids"})

    @property
    def name(self) -> str:
        return "org_parent_constraint"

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
        if not context.parent_ids:
            return candidates

        parent_ids = set(context.parent_ids)

        for candidate in candidates:
            relations = store.get_relations(candidate.entity_id, "subsidiary_of")
            relations.extend(store.get_relations(candidate.entity_id, "member_of"))

            matched = bool(set(relations) & parent_ids)

            candidate.constraint_outcomes.append(
                ConstraintOutcome(
                    constraint_name=self.name,
                    passed=matched,
                    severity=Severity.SOFT,
                    reason=None if matched else "Parent org mismatch",
                    role=ConstraintRole.PARENT_SCOPE,
                )
            )

        emit_constraint_applied(trace, self.name, filtered=0, remaining=len(candidates))

        return candidates
