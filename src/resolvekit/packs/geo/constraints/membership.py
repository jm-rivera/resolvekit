"""Membership constraint for geo entities."""

from copy import copy
from typing import Self

from resolvekit.core.engine import GroupConstraint, LoadedGroups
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


class GeoMembershipConstraint(GroupConstraint):
    """Check membership relations for geo entities.

    Soft constraint: marks candidates with membership info.
    Useful for entities like EU member states.

    A group has its members on ``context.as_of``, or today. An organization that is
    no published group also has the entities linked to it by ``member_of``.
    """

    def __init__(self) -> None:
        self._groups: LoadedGroups | None = None

    def with_groups(self, groups: LoadedGroups) -> Self:
        bound = copy(self)
        bound._groups = groups
        return bound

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

        members: set[str] = set()
        published = False
        if self._groups is not None:
            for group in self._groups.index.for_entity(str(membership_org)):
                if not group.list.covers(context.as_of):
                    return candidates  # Unknown, so there is nothing to mark.
                members |= self._groups.member_ids(group, context.as_of)
                published = group.list.shipped

        for candidate in candidates:
            if published or candidate.entity_id in members:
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
