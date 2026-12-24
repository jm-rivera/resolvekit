"""Geographic containment: the walk down ``contained_in`` links.

``Resolver.within`` resolves the container, finds what is below it with
``ContainmentAPI`` and reads the output with ``output_values`` or as records.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from itertools import batched
from typing import TYPE_CHECKING, NamedTuple, cast

from resolvekit.core.api.entities.ownership import OwnedEntity, incoming_by_target
from resolvekit.core.linking.containment import (
    COUNTRY_TYPE,
    counts_country_links,
    is_country_link,
)
from resolvekit.core.model.entity_attributes import KNOWN_PIVOTS

if TYPE_CHECKING:
    from collections.abc import Iterable

    from resolvekit.core.engine.interfaces import ResolverBackend

_RELATION = "contained_in"
# A level with more nodes than this is worth reading every country for.
_SMALL_LEVEL = 500
# Pivots of ``EntityRecord.to`` that only read a code, and its system.
_CODE_PIVOTS = {"iso2": "iso2", "iso3": "iso3", "numeric": "iso_numeric"}
_HOLE_BATCH_SIZE = 500


class StartNode(NamedTuple):
    """A node to walk down from.

    ``pack_id`` is the pack that holds the entity. When another pack holds the
    same ID, links to that entity are left out. None accepts links of any pack.
    ``entity_type`` is None for a group, which can lack a record.
    """

    entity_id: str
    entity_type: str | None
    pack_id: str | None = None


class ContainmentStart(NamedTuple):
    """Where a walk starts.

    ``members`` are the members of a group. They count as one level below the nodes.
    """

    nodes: list[StartNode]
    members: list[str]
    as_of: date | None


def select_geographic_container(
    owners: list[OwnedEntity], *, hierarchy_types: frozenset[str]
) -> OwnedEntity | None:
    """Choose the sole geographic hierarchy node among exact matches."""
    nodes = [owner for owner in owners if owner.record.entity_type in hierarchy_types]
    return nodes[0] if len(nodes) == 1 else None


class ContainmentAPI:
    """The walk down from containers. A resolver keeps one for its lifetime."""

    def __init__(self, *, runner: ResolverBackend) -> None:
        self._runner = runner
        self._country_paths: frozenset[str] | None = None

    def contained_ids(
        self,
        start: Iterable[StartNode],
        *,
        members: Iterable[str] = (),
        entity_type: frozenset[str] | None = None,
        max_depth: int | None = None,
        as_of: date | None = None,
        exclude_nested_countries: bool = False,
    ) -> list[str]:
        """Return the IDs of all entities below the start nodes, sorted.

        Each level of the graph takes one read of its links and one of its types.
        IDs that no store holds are walked and left out of the result.

        Args:
            start: Nodes to walk down from. They are not part of the result.
            members: Entities one level below the start nodes, besides those that a
                link places there.
            entity_type: Types to keep in the result. Every type is walked, except
                that a search for countries alone skips branches without any.
            max_depth: Number of levels to walk. None means all.
            as_of: Date on which a link must be active, in the half-open interval
                ``[valid_from, valid_until)``. None means today.
            exclude_nested_countries: Ignore links between two countries.
        """
        nodes = {node.entity_id: node for node in start}
        types = {
            node.entity_id: node.entity_type
            for node in nodes.values()
            if node.entity_type is not None
        }
        packs = {node.entity_id: node.pack_id for node in nodes.values()}
        effective_as_of = as_of if as_of is not None else date.today()
        # Members of a group count even where the only link to them is ignored.
        unlinked = set(members)
        visited = set(nodes)
        frontier = set(nodes)
        depth = 0

        while frontier and (max_depth is None or depth < max_depth):
            children_by_parent = incoming_by_target(
                frontier,
                target_packs=packs if depth == 0 else {},
                relation_type=_RELATION,
                as_of=effective_as_of,
                runner=self._runner,
            )
            unseen = unlinked.union(*children_by_parent.values()) - visited
            if entity_type == {COUNTRY_TYPE}:
                unseen = self._on_country_paths(unseen)
            types.update(self._runner.entity_types_by_id(unseen))
            if exclude_nested_countries:
                # A territory may have both a geographic parent and an
                # administrative country parent. It stays unvisited until a link
                # that counts reaches it.
                linked = unlinked.copy()
                for parent, children in children_by_parent.items():
                    parent_type = types.get(parent)
                    if counts_country_links(parent_type):
                        linked.update(
                            child
                            for child in children
                            if not is_country_link(types.get(child), parent_type)
                        )
                    else:
                        linked |= children
                unseen &= linked
            unlinked = set()
            visited |= unseen
            frontier = unseen
            depth += 1

        return sorted(
            eid
            for eid in visited - nodes.keys()
            if eid in types and (entity_type is None or types[eid] in entity_type)
        )

    def _on_country_paths(self, entity_ids: set[str]) -> set[str]:
        """Leave out nodes that are no country and have none anywhere below them.

        Finding these nodes reads every country, which takes longer than walking a
        small level. All nodes are returned until a large level needs the answer.
        """
        if self._country_paths is None and len(entity_ids) > _SMALL_LEVEL:
            self._country_paths = self._countries_and_above()
        if self._country_paths is None:
            return entity_ids
        return entity_ids & self._country_paths

    def _countries_and_above(self) -> frozenset[str] | None:
        """Return the IDs of the countries and of all nodes above one.

        None means unknown, because the stores cannot list entities by type or one
        of them fails. Dates are ignored, so the set can hold more IDs than one walk
        needs. The stores do not change while open, so the caller can keep it.
        """
        # Packs can hold different links for one ID, so each is read in turn.
        stores = [
            self._runner.store_for_domain(pack) for pack in self._runner.available_packs
        ]
        try:
            level = [
                record
                for store in stores
                for record in store.list_entities_by_type(COUNTRY_TYPE)
            ]
            if not level:
                return None
            found = {record.entity_id for record in level}
            while level:
                parents = {
                    link.target_id
                    for record in level
                    for link in record.relations
                    if link.relation_type == _RELATION
                } - found
                found |= parents
                level = [
                    record
                    for store in stores
                    for record in store.bulk_get_entities(sorted(parents)).values()
                ]
        except sqlite3.Error:
            # The walk itself reads every node, and reports a store it needs.
            return None
        return frozenset(found)


def output_values(
    entity_ids: list[str], to: str, *, runner: ResolverBackend
) -> list[str | None]:
    """Return ``EntityRecord.to(to)`` for each ID.

    Records are loaded only where the names and codes tables do not hold the value.

    Args:
        entity_ids: IDs of entities the stores hold.
        to: Scalar pivot, already validated.
        runner: Backend to read from.
    """
    if to == "name":
        names = runner.canonical_names_by_id(set(entity_ids))
        return [names[eid] for eid in entity_ids]

    if system := _CODE_PIVOTS.get(to):
        codes = runner.codes_by_id(set(entity_ids), system)
        return [codes.get(eid) for eid in entity_ids]

    values: dict[str, object] = {}
    if to not in KNOWN_PIVOTS and not to.startswith("name:"):
        # An entity without the code can have an attribute of the same name, and
        # its record raises an error when it has neither.
        values.update(runner.codes_by_id(set(entity_ids), to))
    holes = [eid for eid in entity_ids if eid not in values]
    for batch in batched(holes, _HOLE_BATCH_SIZE):
        records = runner.bulk_get_entities(list(batch))
        values.update((eid, records[eid].to(to)) for eid in batch)
    return cast("list[str | None]", [values[eid] for eid in entity_ids])
