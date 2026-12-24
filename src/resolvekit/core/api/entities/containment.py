"""ContainmentAPI — geographic containment traversal collaborator.

Owns the reverse BFS walk over ``contained_in`` edges.  Depends only on the
``ResolverBackend`` protocol (calls ``get_reverse_relations`` and
``get_entity``); the facade's public ``Resolver.within`` resolves the container
and delegates to ``ContainmentAPI.within``.

Parallel to ``GroupAPI``: constructed once in ``Resolver.__init__``, reused
across all calls.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from resolvekit.core.api.entities.ownership import OwnedEntity, incoming_relations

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
        stop_at: str | None = None,
        exclude_nested_countries: bool = False,
    ) -> list[EntityRecord]:
        """Reverse BFS from *container_id* over *relation* edges.

        Returns hydrated, deduplicated ``EntityRecord``s for all descendants,
        sorted by ``entity_id``.  ``entity_type`` filters the output only;
        intermediate nodes are always traversed.  ``recursive=False`` stops
        after the first hop (equivalent to ``max_depth=1``).  The
        ``container_id`` is seeded into the visited set so a back-edge cannot
        surface it in results.

        Each node is hydrated at most once.  When ``stop_at`` or
        ``exclude_nested_countries`` needs entity types during the walk, each
        level's new children are hydrated in one ``bulk_get_entities`` call and
        kept for the final output; otherwise one call hydrates the result.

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
            stop_at: Include nodes of this type without traversing their children.
            exclude_nested_countries: Ignore political country-to-country edges
                below the container.  The container itself is never loaded;
                callers set this for continent and subregion containers only.
            as_of: Edge validity filter (half-open ``[valid_from, valid_until)``).
                ``None`` means today, as in ``GroupAPI.members_of``.

        Returns:
            Sorted list of hydrated ``EntityRecord``s (sorted by ``entity_id``).
        """
        effective_as_of = as_of if as_of is not None else date.today()
        needs_types = exclude_nested_countries or stop_at is not None
        # Records hydrated so far, kept across levels and reused for the output.
        records_by_id: dict[str, EntityRecord] = {}

        def is_country(eid: str) -> bool:
            record = records_by_id.get(eid)
            return record is not None and record.entity_type == "geo.country"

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
            if needs_types:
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
                skip_countries = exclude_nested_countries and is_country(node)
                for child in children:
                    if child in visited or (skip_countries and is_country(child)):
                        continue
                    visited.add(child)
                    result_ids.append(child)
                    next_frontier.append(child)
            depth += 1
            if not recursive:
                # recursive=False ≡ max_depth=1 — stop after the first hop.
                break
            if stop_at:
                next_frontier = [
                    eid
                    for eid in next_frontier
                    if eid not in records_by_id
                    or records_by_id[eid].entity_type != stop_at
                ]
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
