"""Containment constraint for geo entities."""

from collections import deque
from collections.abc import Iterable, Set
from copy import copy
from dataclasses import dataclass
from datetime import date
from typing import Self, override

from rapidfuzz.distance import OSA

from resolvekit._core.engine import GroupConstraint, LoadedGroups
from resolvekit._core.explain import TraceSink, emit_constraint_applied
from resolvekit._core.linking.containment import (
    COUNTRY_RELATION,
    countries_with_code,
    counts_country_links,
    has_countries,
    is_country_link,
)
from resolvekit._core.model import (
    Candidate,
    ConstraintOutcome,
    ConstraintRole,
    MatchTier,
    Query,
    ResolutionContext,
    Severity,
)
from resolvekit._core.store import EntityStore
from resolvekit._core.util.normalization import without_accents
from resolvekit._packs.geo.sources.exact_code import find_code_owners
from resolvekit._packs.geo.sources.optional_phrase import _split_phrases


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

    def is_named_by(self, namesakes: set[str]) -> bool:
        """Whether a text with these *namesakes* is the name of a parent."""
        return not namesakes.isdisjoint(self.countries | self.groupings)


class GeoContainmentConstraint(GroupConstraint):
    """Check if candidates are within a parent or the context country.

    ``parent_ids`` accepts only what is inside a parent. ``country`` accepts the
    country itself as well, so "France" with the country FR is France. With both, a
    candidate has to pass each of them. A country code that no loaded country has
    accepts nothing.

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

    context_keys = frozenset({"country", "parent_ids"})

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

    @override
    def _admitted(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> set[str] | None:
        if self._max_depth is not None:
            return None
        for scope in self._scopes(context, store):
            entity_ids = entity_ids & self._admitted_by(scope, store)
        return entity_ids

    def _admitted_by(self, scope: _Scope, store: EntityStore) -> set[str]:
        """Return the entities that *scope* accepts for most texts."""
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
            if not self._is_contained(
                parent,
                countries=countries,
                groupings=groupings,
                members=members,
                store=store,
            ):
                found.remove(parent)
        return found | scope.hinted

    @override
    def _named(
        self, query: Query, context: ResolutionContext, store: EntityStore
    ) -> set[str] | None:
        scopes = self._scopes(context, store)
        if not scopes:
            return None
        namesakes = set(store.lookup_name_exact(query.normalized.normalized))
        named = any(scope.is_named_by(namesakes) for scope in scopes)
        return namesakes if named else None

    def apply(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        store: EntityStore,
        trace: TraceSink,
    ) -> list[Candidate]:
        scopes = self._scopes(context, store)
        if not scopes:
            return candidates

        result = []
        filtered_count = 0
        namesakes = set(store.lookup_name_exact(query.normalized.normalized))
        names_parent = any(scope.is_named_by(namesakes) for scope in scopes)
        hinted = set[str]().union(*(scope.hinted for scope in scopes))
        accepted = hinted and _named_by(query, hinted, namesakes, store)

        for candidate in candidates:
            named = candidate.entity_id in hinted and (
                candidate.entity_id in accepted or _matched_elsewhere(candidate)
            )
            contained = (not names_parent or candidate.entity_id in namesakes) and all(
                (named and candidate.entity_id in scope.hinted)
                or self._is_contained(
                    candidate.entity_id,
                    countries=scope.countries,
                    groupings=scope.groupings,
                    members=scope.members,
                    store=store,
                )
                for scope in scopes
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
            if self._max_depth is None:
                parents = [*parents, *store.get_relations(current, COUNTRY_RELATION)]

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


def _linked_below(
    parents: set[str],
    store: EntityStore,
    *,
    crossing_countries: Set[str] | None = None,
) -> set[str]:
    """Return what ``contained_in`` and ``in_country`` links place below *parents*.

    With *crossing_countries*, a link between two countries counts only if it leads to
    one of these.
    """
    found: set[str] = set()
    level = parents
    while level:
        links = store.bulk_get_reverse_relations(level, "contained_in")
        placed = store.bulk_get_reverse_relations(level, COUNTRY_RELATION)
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
        below.update(*placed.values())
        level = below - found
        found |= below
    return found


def _named_by(
    query: Query, countries: set[str], namesakes: set[str], store: EntityStore
) -> set[str]:
    """Return those of the *countries* that the whole text names.

    *namesakes* are the entities with the text as a stored name. One wrong letter
    is allowed only when there are none. Accents do not count as wrong letters.
    """
    text = query.normalized.normalized
    _, code_owners = find_code_owners(query.raw_text, text, store)
    named = countries & namesakes.union(entity_id for entity_id, _ in code_owners)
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
    """Whether a custom capability chose the entity, whatever the text is.

    A candidate from the stored names has no evidence yet when it is checked.
    """
    return any(e.match_tier is MatchTier.EXACT_CODE for e in candidate.sources)
