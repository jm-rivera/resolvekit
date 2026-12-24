"""ContainmentAPI — geographic containment traversal collaborator.

Owns the reverse BFS walk over ``contained_in`` edges.  Depends only on the
``ResolverBackend`` protocol (calls ``get_reverse_relations`` and
``get_entity``); the facade's public ``Resolver.within`` resolves the container
and delegates to ``ContainmentAPI.within``.

Parallel to ``GroupAPI``: constructed once in ``Resolver.__init__``, reused
across all calls.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import TYPE_CHECKING

from resolvekit.core.api.entities.ownership import OwnedEntity, incoming_relations
from resolvekit.core.linking.containment import COUNTRY_TYPE, is_country_link

if TYPE_CHECKING:
    from resolvekit.core.engine.interfaces import ResolverBackend
    from resolvekit.core.model import EntityRecord


def select_geographic_container(
    owners: list[OwnedEntity], *, hierarchy_types: frozenset[str]
) -> OwnedEntity | None:
    """Choose the sole geographic hierarchy node among exact matches."""
    nodes = [owner for owner in owners if owner.record.entity_type in hierarchy_types]
    return nodes[0] if len(nodes) == 1 else None


class ContainmentAPI:
    """Geographic containment traversal.  Constructed once in ``Resolver.__init__``.

    Args:
        runner: ``ResolverBackend`` for relation and entity queries.
    """

    def __init__(self, *, runner: ResolverBackend) -> None:
        self._runner = runner
        self._country_paths: dict[str, frozenset[str]] = {}

    def within(
        self,
        *,
        container_id: str,
        container_pack: str | None = None,
        relation: str = "contained_in",
        entity_type: frozenset[str] | None,
        recursive: bool,
        max_depth: int | None,
        as_of: date | None,
        exclude_nested_countries: bool = False,
    ) -> list[EntityRecord]:
        """Reverse BFS from *container_id* over *relation* edges.

        Returns hydrated, deduplicated ``EntityRecord``s for all descendants,
        sorted by ``entity_id``.  ``entity_type`` filters the output only;
        intermediate nodes are always traversed.  ``recursive=False`` stops
        after the first hop (equivalent to ``max_depth=1``).  The
        ``container_id`` is seeded into the visited set so a back-edge cannot
        surface it in results.

        Each node is hydrated at most once.  When ``exclude_nested_countries``
        needs entity types during the walk, each level's new children are
        hydrated in one ``bulk_get_entities`` call and kept for the final output;
        otherwise one call hydrates the result.  A search for countries alone
        skips nodes that are no country and have none anywhere below them.

        Args:
            container_id: Entity ID of the geographic container.
            container_pack: Pack that holds the container.  When another pack
                holds the same ID, relations to that entity are left out.
            relation: Relation type to walk (default ``"contained_in"``).
                Kept as an internal arg for testability; not exposed publicly.
            entity_type: If given, keep only descendants whose
                ``EntityRecord.entity_type`` is in this set.  ``None`` keeps all.
            recursive: Walk transitively when ``True``.  ``False`` ⇒ one hop.
            max_depth: Bound the descent in hops.  ``None`` means unbounded.
            exclude_nested_countries: Ignore links between two countries.  The
                container itself is never loaded; callers set this from
                ``counts_country_links``.
            as_of: Edge validity filter (half-open ``[valid_from, valid_until)``).
                ``None`` means today, as in ``GroupAPI.members_of``.

        Returns:
            Sorted list of hydrated ``EntityRecord``s (sorted by ``entity_id``).
        """
        effective_as_of = as_of if as_of is not None else date.today()
        relevant = (
            self._countries_and_above(relation)
            if entity_type == {COUNTRY_TYPE}
            else None
        )
        # Records hydrated so far, kept across levels and reused for the output.
        records_by_id: dict[str, EntityRecord] = {}

        def type_of(eid: str) -> str | None:
            record = records_by_id.get(eid)
            return record.entity_type if record is not None else None

        # Seed the visited set with the container itself so a back-edge can't
        # surface it in results.
        visited: set[str] = {container_id}
        result_ids: list[str] = []

        frontier: list[str] = [container_id]
        depth = 0

        while frontier:
            if max_depth is not None and depth >= max_depth:
                break
            children_by_node = [
                (
                    node,
                    incoming_relations(
                        node,
                        pack_id=container_pack if node == container_id else None,
                        relation_type=relation,
                        as_of=effective_as_of,
                        runner=self._runner,
                    ),
                )
                for node in frontier
            ]
            if relevant is not None:
                children_by_node = [
                    (node, [child for child in children if child in relevant])
                    for node, children in children_by_node
                ]
            if exclude_nested_countries:
                unseen = list(
                    dict.fromkeys(
                        child
                        for _, children in children_by_node
                        for child in children
                        if child not in visited and child not in records_by_id
                    )
                )
                if unseen:
                    records_by_id.update(self._runner.bulk_get_entities(unseen))
            next_frontier: list[str] = []
            for node, children in children_by_node:
                # A territory may have both a geographic parent and an
                # administrative country parent. Skip the latter edge before
                # marking it visited so a geographic path can still reach it.
                for child in children:
                    if child in visited or (
                        exclude_nested_countries
                        and is_country_link(type_of(child), type_of(node))
                    ):
                        continue
                    visited.add(child)
                    result_ids.append(child)
                    next_frontier.append(child)
            depth += 1
            if not recursive:
                # recursive=False ≡ max_depth=1 — stop after the first hop.
                break
            frontier = next_frontier

        # Hydrate what the walk did not already load, in one batch.  Bulk bypasses
        # the per-entity SQLite LRU cache, which is acceptable because within()'s
        # result set is not reused across calls.
        missing = [eid for eid in result_ids if eid not in records_by_id]
        if missing:
            records_by_id.update(self._runner.bulk_get_entities(missing))
        records: list[EntityRecord] = []
        for eid in result_ids:  # preserve BFS-collected order pre-sort
            entity = records_by_id.get(eid)  # None-on-missing: absent IDs skipped
            if entity is None:
                continue
            if entity_type is not None and entity.entity_type not in entity_type:
                continue
            records.append(entity)

        records.sort(key=lambda e: e.entity_id)
        return records

    def _countries_and_above(self, relation: str) -> frozenset[str] | None:
        """Return the IDs of the countries and of all nodes above one.

        None means unknown, because the stores cannot list entities by type or one
        of them fails. Dates are ignored, so the set can hold more IDs than one walk
        needs. The stores do not change while open, so the answer is kept.
        """
        if relation in self._country_paths:
            return self._country_paths[relation]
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
                    if link.relation_type == relation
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
        self._country_paths[relation] = frozenset(found)
        return self._country_paths[relation]
