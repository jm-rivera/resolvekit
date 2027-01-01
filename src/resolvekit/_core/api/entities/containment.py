"""Geographic containment: the walk down ``contained_in`` and ``in_country`` links.

``Resolver.within`` resolves the container, finds what is below it with
``ContainmentAPI`` and reads the output with ``output_values`` or as records.
"""

from __future__ import annotations

import sqlite3
from contextlib import suppress
from datetime import date
from functools import cached_property
from itertools import batched
from typing import TYPE_CHECKING, NamedTuple, cast

from resolvekit._core.api.entities.ownership import OwnedEntity, incoming_by_target
from resolvekit._core.api.output_spec import OutputTarget, read_target
from resolvekit._core.entity_types import has_type
from resolvekit._core.linking.containment import (
    COUNTRY_RELATION,
    COUNTRY_TYPE,
    counts_country_links,
)
from resolvekit._core.linking.retired import retired_records

if TYPE_CHECKING:
    from collections.abc import Iterable

    from resolvekit._core.engine import OwnRecords
    from resolvekit._core.engine.interfaces import ResolverBackend
    from resolvekit._core.store import EntityStore

_RELATION = "contained_in"
# Links and values are read in parts, so that a large answer needs little memory
# besides itself.
_WALK_BATCH_SIZE = 4500
_VALUE_BATCH_SIZE = 9000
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


def select_container(
    owners: list[OwnedEntity], *, hierarchy_types: frozenset[str], own: OwnRecords
) -> OwnedEntity | None:
    """Choose the container among the records with one name or ID.

    A record of the user's own data comes first if it contains anything, and last if
    it does not. Then the sole geographic hierarchy node is chosen.
    """
    used = [owner for owner in owners if owner.record.entity_id in own.used]
    held = [owner for owner in owners if owner.record.entity_id not in own.empty]
    owners = used or held or owners
    if len(owners) == 1:
        return owners[0]
    nodes = [owner for owner in owners if owner.record.entity_type in hierarchy_types]
    return nodes[0] if len(nodes) == 1 else None


class ContainmentAPI:
    """The walk down from containers. A resolver keeps one for its lifetime.

    What it learns about the countries is kept, because the stores do not change
    while they are open.
    """

    def __init__(self, *, runner: ResolverBackend) -> None:
        self._runner = runner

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
        """Return the IDs of everything below the start nodes, sorted.

        An ID that no store holds is walked too. Without ``entity_type`` it is in the
        result, and ``output_values`` leaves it out.

        Args:
            start: Nodes to walk down from. They are not part of the result.
            members: Entities one level below the start nodes, besides those that a
                link places there.
            entity_type: Types to keep in the result, with their subtypes. Every type
                is walked, except that a search for countries alone skips branches
                without any.
            max_depth: Number of levels to walk. None means all.
            as_of: Date on which a link must be active, in the half-open interval
                ``[valid_from, valid_until)``. None means today.
            exclude_nested_countries: Ignore links between two countries.
        """
        nodes = {node.entity_id: node for node in start}
        packs = {node.entity_id: node.pack_id for node in nodes.values()}
        effective_as_of = as_of if as_of is not None else date.today()
        only_countries = entity_type == {COUNTRY_TYPE}
        listed: frozenset[str] | None = None
        countries: set[str] | frozenset[str] = frozenset()
        # Members of a group count even where the only link to them is ignored.
        unseen = set(members)
        visited = set(nodes)
        frontier = list(nodes)
        depth = 0

        # A link to the country skips levels, and no country has one.
        follow_country = max_depth is None and not only_countries

        while frontier and (max_depth is None or depth < max_depth):
            below_countries: set[str] = set()
            # Not batched(), which allocates a whole batch for a frontier of one.
            for i in range(0, len(frontier), _WALK_BATCH_SIZE):
                for parent, children in incoming_by_target(
                    frontier[i : i + _WALK_BATCH_SIZE],
                    target_packs=packs if depth == 0 else {},
                    relation_type=_RELATION,
                    as_of=effective_as_of,
                    runner=self._runner,
                ).items():
                    if exclude_nested_countries and (
                        counts_country_links(nodes[parent].entity_type)
                        if depth == 0
                        else parent in countries
                    ):
                        below_countries.update(children)
                    else:
                        unseen.update(children)
                if follow_country:
                    placed = self._runner.bulk_get_reverse_relations(
                        entity_ids=frontier[i : i + _WALK_BATCH_SIZE],
                        relation_type=COUNTRY_RELATION,
                        as_of=effective_as_of,
                    )
                    unseen.update(*placed.values())
            unseen -= visited
            below_countries -= visited
            if not unseen and not below_countries:
                break
            if exclude_nested_countries or only_countries:
                if depth == 0:
                    listed = self._countries()
                    countries = set() if listed is None else listed
                if listed is None:
                    countries |= self._countries_among(unseen | below_countries)
            # A territory may have both a geographic parent and an administrative
            # country parent. It stays unvisited until a link that counts reaches it.
            unseen |= below_countries - countries
            if only_countries and (paths := self._country_paths()) is not None:
                unseen &= paths
            visited |= unseen
            # In the order of the index, so that a level reads each page once.
            frontier = sorted(unseen)
            unseen = set()
            depth += 1

        if not depth:
            return []
        found = visited - nodes.keys()
        if only_countries:
            found &= countries
        elif entity_type is not None:
            types = self._runner.entity_types_by_id(found)
            found = {eid for eid, kind in types.items() if has_type(kind, entity_type)}
            found |= self._runner.ids_with_other_type(types.keys() - found, entity_type)
        return sorted(found)

    def _countries_among(self, entity_ids: set[str]) -> set[str]:
        types = self._runner.entity_types_by_id(entity_ids)
        return {eid for eid, kind in types.items() if kind == COUNTRY_TYPE}

    def _countries(self) -> frozenset[str] | None:
        """Return the IDs of all countries, or None if the stores cannot list them."""
        with suppress(sqlite3.Error):
            return self._listed_countries
        # The walk reports a store that it needs.
        return None

    def _country_paths(self) -> frozenset[str] | None:
        """Return the countries and every node above one, or None if unknown."""
        with suppress(sqlite3.Error):
            return self._countries_and_above
        return None

    @cached_property
    def _listed_countries(self) -> frozenset[str] | None:
        listed: set[str] = set()
        for store in self._stores():
            ids = store.entity_ids_by_type(COUNTRY_TYPE)
            if ids is None:
                return None
            listed |= ids
        # The first store that holds an ID gives its type.
        return frozenset(self._countries_among(listed))

    @cached_property
    def _countries_and_above(self) -> frozenset[str] | None:
        """The nodes that a search for countries has to walk.

        Dates are ignored, so there can be more nodes than one walk needs. The links
        of every ID are read from every store, because a pack can link an ID that it
        does not hold.
        """
        level = self._listed_countries
        if level is None:
            return None
        found = set(level)
        retired = retired_records(self._runner)
        while level:
            above: set[str] = set()
            for store in self._stores():
                targets = store.relation_targets(level, _RELATION)
                if targets is None:
                    return None
                above |= {retired.replacement_of(one) or one for one in targets}
            level = above - found
            found |= level
        return frozenset(found)

    def _stores(self) -> list[EntityStore]:
        runner = self._runner
        return [runner.store_for_domain(pack) for pack in runner.available_packs]


def output_values(
    entity_ids: list[str], target: OutputTarget, *, runner: ResolverBackend
) -> list[str | int | float | bool | None]:
    """Return the output for each ID that a store holds, or ``None``.

    Records are loaded only where the names and codes tables do not hold the value.

    Args:
        entity_ids: IDs to read.
        target: Compiled output that is one value.
        runner: Backend to read from.
    """
    output: list[str | int | float | bool | None] = []
    for i in range(0, len(entity_ids), _VALUE_BATCH_SIZE):
        batch = entity_ids[i : i + _VALUE_BATCH_SIZE]
        values = _read_values(set(batch), target, runner=runner)
        output += [values[eid] for eid in batch if eid in values]
    return output


def _read_values(
    entity_ids: set[str], target: OutputTarget, *, runner: ResolverBackend
) -> dict[str, str | int | float | bool | None]:
    if target.raw == "name":
        return {**runner.canonical_names_by_id(entity_ids)}

    if target.kind == "computed" and (system := _CODE_PIVOTS.get(target.raw)):
        codes = runner.codes_by_id(entity_ids, system)
        holes = runner.entity_types_by_id(entity_ids - codes.keys())
        return {**codes, **dict.fromkeys(holes)}

    values: dict[str, object] = {}
    if target.kind == "code":
        # An entity without the code can have an attribute of the same name.
        values.update(runner.codes_by_id(entity_ids, target.raw))
    for batch in batched(sorted(entity_ids - values.keys()), _HOLE_BATCH_SIZE):
        records = runner.bulk_get_entities(list(batch))
        values.update(
            (eid, read_target(record, target)) for eid, record in records.items()
        )
    return cast("dict[str, str | int | float | bool | None]", values)
