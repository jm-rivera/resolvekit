"""Containment constraint for geo entities."""

from collections import deque
from collections.abc import Iterable, Set
from copy import copy
from dataclasses import dataclass
from datetime import date
from typing import Final, Self, override

from resolvekit._core.engine import GroupConstraint, LoadedGroups
from resolvekit._core.linking.containment import (
    countries_with_code,
    counts_country_links,
    has_countries,
    is_country_link,
)
from resolvekit._core.model import ResolutionContext
from resolvekit._core.store import EntityStore

# For more records, following the links down from the parents is faster than
# following them up from each record.
_MOST_RECORDS: Final = 50


@dataclass(frozen=True, slots=True)
class _Scope:
    """What one key of the context asks for.

    Attributes:
        hinted: The entities with the country code of the context. Empty for
            ``parent_ids``.
        countries: The parents that are countries, or the hinted ones.
        groupings: The other parents.
        members: The members of parents that are groups.
    """

    hinted: set[str]
    countries: set[str]
    groupings: set[str]
    members: set[str]


class GeoContainmentConstraint(GroupConstraint):
    """Check if candidates are within a parent or the context country.

    ``parent_ids`` accepts only what is inside a parent. ``country`` accepts the
    country itself as well, so "France" with the country FR is France. With both, a
    candidate has to pass each of them. A country code that no loaded country has
    accepts nothing.

    A link from a territory to its sovereign counts only when the parent is
    itself a country, as ``core.linking.containment`` defines.

    A parent that is a group, by ID or by name, contains its members on
    ``context.as_of``, or today, and what is below them. It also contains what a
    ``contained_in`` link places in it. A name stands for what
    ``LoadedGroups.container`` says. Before ``with_groups`` every parent is an ID.
    """

    context_keys = frozenset({"country", "parent_ids"})

    def __init__(self) -> None:
        self._groups: LoadedGroups | None = None

    def with_groups(self, groups: LoadedGroups) -> Self:
        bound = copy(self)
        bound._groups = groups
        return bound

    @property
    def name(self) -> str:
        return "geo_containment_constraint"

    def is_active(self, context: ResolutionContext) -> bool:
        return bool(context.parent_ids or context.country)

    @override
    def accepts_parent(self, parent_id: str) -> bool:
        # Most groups have no record in the packs.
        return self._groups is not None and any(self._groups.container(parent_id))

    def keep(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> set[str]:
        for scope in self._scopes(context, store):
            if len(entity_ids) > _MOST_RECORDS:
                entity_ids = entity_ids & self._admitted_by(scope, store)
            else:
                entity_ids = {
                    entity_id
                    for entity_id in entity_ids
                    if entity_id in scope.hinted
                    or self._is_contained(entity_id, scope, store)
                }
        return entity_ids

    def _admitted_by(self, scope: _Scope, store: EntityStore) -> set[str]:
        """Return every entity that *scope* accepts."""
        countries, groupings, members = scope.countries, scope.groupings, scope.members
        found = _linked_below(countries, store)
        if groupings:
            found |= members
            found |= _linked_below(
                groupings | members, store, crossing_countries=groupings
            )
        # A parent is found when it links to itself, which does not place it.
        parents = countries | groupings
        for parent in parents & found:
            if not self._is_contained(parent, scope, store):
                found.remove(parent)
        return found | scope.hinted

    def _scopes(self, context: ResolutionContext, store: EntityStore) -> list[_Scope]:
        """Return what each key of the context asks for. A candidate must pass all.

        Data without countries cannot apply a country code.
        """
        scopes = []
        if context.country:
            hinted = set(countries_with_code(context.country, store))
            if hinted or has_countries(store):
                scopes.append(_Scope(hinted, hinted, set(), set()))
        if context.parent_ids:
            scopes.append(self._parent_scope(context.parent_ids, context.as_of, store))
        return scopes

    def _parent_scope(
        self, parent_ids: Iterable[str], as_of: date | None, store: EntityStore
    ) -> _Scope:
        """Return what ``parent_ids`` asks for: what is inside any of them."""
        countries: set[str] = set()
        groupings: set[str] = set()
        members: set[str] = set()
        for reference in parent_ids:
            parent_id = reference
            published = False
            if self._groups is not None:
                container = self._groups.container(reference)
                parent_id = container.place or reference
                for group in container.groups:
                    groupings.update((group.id, *group.entities))
                    members |= self._groups.member_ids(group, as_of)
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
                members |= self._groups.linked_across_packs(one, as_of)
        return _Scope(set(), countries, groupings, members)

    @staticmethod
    def _type_of(entity_id: str, store: EntityStore) -> str | None:
        entity = store.get_entity(entity_id)
        return entity.entity_type if entity is not None else None

    def _is_contained(self, entity_id: str, scope: _Scope, store: EntityStore) -> bool:
        if scope.countries and self._is_below(entity_id, scope.countries, store):
            return True
        # Telling countries apart loads entities, so do it only for an entity that
        # some path links to a grouping.
        return (
            bool(scope.groupings)
            and self._is_below(entity_id, scope.groupings, store, members=scope.members)
            and self._is_below(
                entity_id,
                scope.groupings,
                store,
                members=scope.members,
                skip_sovereign_links=True,
            )
        )

    def _is_below(
        self,
        entity_id: str,
        parent_ids: set[str],
        store: EntityStore,
        *,
        members: Set[str] = frozenset(),
        skip_sovereign_links: bool = False,
    ) -> bool:
        """Whether ``contained_in`` links lead from the entity to one of the parents.

        A member counts as linked to a parent.
        """
        visited = {entity_id}
        queue = deque([entity_id])
        while queue:
            current = queue.popleft()
            if current in members:
                return True
            for parent in store.get_relations(current, "contained_in"):
                if parent == entity_id:
                    continue
                if parent in parent_ids:
                    return True
                if skip_sovereign_links and is_country_link(
                    self._type_of(current, store), self._type_of(parent, store)
                ):
                    continue
                if parent not in visited:
                    visited.add(parent)
                    queue.append(parent)
        return False


def _linked_below(
    parents: set[str],
    store: EntityStore,
    *,
    crossing_countries: Set[str] | None = None,
) -> set[str]:
    """Return what ``contained_in`` links place below any of *parents*.

    With *crossing_countries*, a link between two countries counts only if it leads to
    one of these.
    """
    found: set[str] = set()
    level = parents
    while level:
        links = store.bulk_get_reverse_relations(level, "contained_in")
        below = {source for sources in links.values() for source in sources}
        if crossing_countries is not None:
            types = store.entity_types_by_id(below | links.keys())
            below = {
                source
                for target, sources in links.items()
                for source in sources
                if target in crossing_countries
                or not is_country_link(types.get(source), types.get(target))
            }
        level = below - found
        found |= below
    return found
