"""Membership constraint for geo entities."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from resolvekit.core.engine import Constraint
from resolvekit.core.explain import TraceSink, emit_constraint_applied
from resolvekit.core.model import (
    Candidate,
    ConstraintOutcome,
    ConstraintRole,
    Query,
    ResolutionContext,
    Severity,
)
from resolvekit.core.store import EntityStore
from resolvekit.packs.geo.constraints._groups import group_scope

if TYPE_CHECKING:
    from resolvekit.core.groups import GroupIndex


class GeoMembershipConstraint(Constraint):
    """Check membership relations for geo entities.

    Soft constraint: marks candidates with membership info.
    Useful for entities like EU member states.

    A shipped group has its members on ``context.as_of``, or today. Another
    organization has the entities linked to it by ``member_of``.
    """

    def __init__(self, *, groups: "Callable[[], GroupIndex] | None" = None) -> None:
        """Create the constraint.

        Args:
            groups: Returns the shipped groups. Called only for a context that names
                an organization. None reads links alone.
        """
        self._groups = groups

    @property
    def name(self) -> str:
        return "geo_membership_constraint"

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
        # Only apply if context has membership hints
        if not context.attributes.get("membership_org"):
            return candidates

        membership_org = context.attributes["membership_org"]

        members: frozenset[str] | None = None
        for group in (
            self._groups().for_entity(str(membership_org)) if self._groups else ()
        ):
            if not group.list.covers(context.as_of):
                return candidates  # Unknown, so there is nothing to mark.
            members = group_scope(group, as_of=context.as_of, store=store).members

        for candidate in candidates:
            if members is not None:
                is_member = candidate.entity_id in members
            elif context.as_of is not None:
                is_member = membership_org in store.get_relations_as_of(
                    candidate.entity_id, "member_of", context.as_of
                )
            else:
                is_member = membership_org in store.get_relations(
                    candidate.entity_id, "member_of"
                )

            candidate.constraint_outcomes.append(
                ConstraintOutcome(
                    constraint_name=self.name,
                    passed=is_member,
                    severity=Severity.SOFT,
                    reason=None if is_member else f"Not a member of {membership_org}",
                    role=ConstraintRole.MEMBERSHIP_SCOPE,
                )
            )

        emit_constraint_applied(trace, self.name, checked=len(candidates))

        return candidates
