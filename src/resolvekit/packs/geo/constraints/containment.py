"""Containment constraint for geo entities."""

from collections import deque
from collections.abc import Set
from copy import copy
from typing import Self

from rapidfuzz.distance import OSA

from resolvekit.core.engine import GroupConstraint, LoadedGroups
from resolvekit.core.explain import TraceSink, emit_constraint_applied
from resolvekit.core.linking.containment import (
    countries_with_code,
    counts_country_links,
    is_country_link,
)
from resolvekit.core.model import (
    Candidate,
    ConstraintOutcome,
    ConstraintRole,
    MatchTier,
    Query,
    ResolutionContext,
    Severity,
)
from resolvekit.core.store import EntityStore
from resolvekit.core.util.normalization import without_accents
from resolvekit.packs.geo.sources.exact_code import _MATCHABLE_CATCHALL_SYSTEMS
from resolvekit.packs.geo.sources.optional_phrase import _split_phrases


class GeoContainmentConstraint(GroupConstraint):
    """Check if candidates are within a parent or the context country.

    ``parent_ids`` accepts only what is inside a parent. ``country`` accepts the
    country itself as well, so "France" with the country FR is France.

    Follow the full ancestor chain by default. Local units can be more than
    five links below their country when statistical areas intervene. An explicit
    max_depth limits the number of edges traversed along each path.

    A link from a territory to its sovereign counts only when the parent is
    itself a country, as ``core.linking.containment`` defines.

    A parent that is a group, by ID or by name, contains its members on
    ``context.as_of``, or today, and what is below them. It also contains what a
    ``contained_in`` link places in it. A name stands for what
    ``LoadedGroups.container`` says. Before ``with_groups`` every parent is an ID.

    Text that is the name of a parent or of the context country asks for that
    entity. Only candidates with that exact name remain, so "France" within
    France cannot become French Guiana on a weaker match.

    The context country matches only text that names it in full: its name, its
    code, or its name with one wrong letter. Text that is a stored name of other
    entities only does not, so "Guinea" with the country GW is not Guinea-Bissau.
    Nor does part of a name, because "Uited States" with the country MX would then
    be the United Mexican States.
    """

    def __init__(self, max_depth: int | None = None) -> None:
        """Create the constraint.

        Args:
            max_depth: Number of links to follow. None means all.
        """
        self._max_depth = max_depth
        self._groups: LoadedGroups | None = None

    def with_groups(self, groups: LoadedGroups) -> Self:
        bound = copy(self)
        bound._groups = groups
        return bound

    @property
    def name(self) -> str:
        return "geo_containment_constraint"

    def retrieval_scope(self, context: ResolutionContext) -> bool:
        return bool(context.parent_ids or context.country)

    def _accepts_parent(self, parent_id: str) -> bool:
        # Most groups have no record in the packs.
        return self._groups is not None and any(self._groups.container(parent_id))

    def apply(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        store: EntityStore,
        trace: TraceSink,
    ) -> list[Candidate]:
        hinted = self._hinted_countries(context, store)
        parent_ids = hinted.union(context.parent_ids or ())
        if not parent_ids:
            return candidates

        countries: set[str] = set()
        groupings: set[str] = set()
        members: set[str] = set()
        for reference in parent_ids:
            parent_id = reference
            published = False
            # The country hint names a country, which is no group.
            if self._groups is not None and reference in (context.parent_ids or ()):
                container = self._groups.container(reference)
                parent_id = container.place or reference
                for group in container.groups:
                    groupings.update((group.id, *group.entities))
                    members |= self._groups.member_ids(group, context.as_of)
                    published = group.list.shipped
            if published:
                continue
            # The user's own data can link members to a place, which stays a place.
            if counts_country_links(self._type_of(parent_id, store)):
                countries.add(parent_id)
            else:
                groupings.add(parent_id)
        if self._groups is not None:
            for one in groupings:
                members |= self._groups.linked_across_packs(one, context.as_of)

        result = []
        filtered_count = 0
        namesakes = set(store.lookup_name_exact(query.normalized.normalized))
        names_parent = not namesakes.isdisjoint(countries | groupings)
        accepted = hinted and _named_by(query, hinted, namesakes, store)

        for candidate in candidates:
            contained = (not names_parent or candidate.entity_id in namesakes) and (
                candidate.entity_id in accepted
                or (candidate.entity_id in hinted and _matched_elsewhere(candidate))
                or self._is_contained(
                    candidate.entity_id,
                    countries=countries,
                    groupings=groupings,
                    members=members,
                    store=store,
                )
            )

            candidate.constraint_outcomes.append(
                ConstraintOutcome(
                    constraint_name=self.name,
                    passed=contained,
                    severity=Severity.HARD,
                    reason=None if contained else "Not contained in specified parent",
                    role=ConstraintRole.CONTAINMENT_SCOPE,
                )
            )

            if contained:
                result.append(candidate)
            else:
                filtered_count += 1

        emit_constraint_applied(
            trace, self.name, filtered=filtered_count, remaining=len(result)
        )

        return result

    @staticmethod
    def _hinted_countries(context: ResolutionContext, store: EntityStore) -> set[str]:
        """Return the entities with the country code in the context."""
        if not context.country:
            return set()
        return set(countries_with_code(context.country, store))

    @staticmethod
    def _type_of(entity_id: str, store: EntityStore) -> str | None:
        entity = store.get_entity(entity_id)
        return entity.entity_type if entity is not None else None

    def _is_contained(
        self,
        entity_id: str,
        *,
        countries: set[str],
        groupings: set[str],
        members: set[str],
        store: EntityStore,
    ) -> bool:
        if countries and self._check_containment(entity_id, countries, store)[0]:
            return True
        # Telling countries apart loads entities, so do it only for a candidate
        # that some path links to a grouping.
        return (
            bool(groupings)
            and self._check_containment(entity_id, groupings, store, members=members)[0]
            and self._check_containment(
                entity_id,
                groupings,
                store,
                members=members,
                skip_sovereign_links=True,
            )[0]
        )

    def _check_containment(
        self,
        entity_id: str,
        parent_ids: set[str],
        store: EntityStore,
        *,
        members: Set[str] = frozenset(),
        skip_sovereign_links: bool = False,
    ) -> tuple[bool, int]:
        """Check if entity is contained in any parent, using BFS.

        A member counts as linked to a parent.
        """
        visited = {entity_id}
        # Queue of (entity_id, depth)
        queue = deque([(entity_id, 0)])

        while queue:
            current, depth = queue.popleft()

            if self._max_depth is not None and depth >= self._max_depth:
                continue

            if current in members:
                return True, depth + 1

            parents = store.get_relations(current, "contained_in")

            for parent in parents:
                if parent == entity_id:
                    continue
                if parent in parent_ids:
                    return True, depth + 1
                if skip_sovereign_links and is_country_link(
                    self._type_of(current, store), self._type_of(parent, store)
                ):
                    continue
                if parent not in visited:
                    visited.add(parent)
                    queue.append((parent, depth + 1))

        return False, 0


def _named_by(
    query: Query, countries: set[str], namesakes: set[str], store: EntityStore
) -> set[str]:
    """Return those of the *countries* that the whole text names.

    *namesakes* are the entities with the text as a stored name. One wrong letter
    is allowed only when there are none. Accents do not count as wrong letters.
    """
    text = query.normalized.normalized
    named = countries & (namesakes | _code_owners(text, store))
    if namesakes:
        return named
    typed = without_accents(text)
    after_phrase = {without_accents(rest) for _, rest in _split_phrases(text)}
    for entity_id in countries - named:
        entity = store.get_entity(entity_id)
        names = {without_accents(n.value_norm) for n in entity.names} if entity else ()
        if not after_phrase.isdisjoint(names) or any(
            OSA.distance(typed, name, score_cutoff=1) <= 1 for name in names
        ):
            named.add(entity_id)
    return named


def _matched_elsewhere(candidate: Candidate) -> bool:
    """Whether a custom matcher chose the entity, whatever the text is.

    A candidate from the stored names has no evidence yet when it is checked.
    """
    return any(e.match_tier is MatchTier.EXACT_CODE for e in candidate.sources)


def _code_owners(text: str, store: EntityStore) -> set[str]:
    """Return the entities that have the text as a code a query can match."""
    return {
        entity_id
        for entity_id, system in store.lookup_code_any(text)
        if system in _MATCHABLE_CATCHALL_SYSTEMS
    }
