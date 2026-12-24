"""Find groups by name, source, entity and member.

Names match exactly after the normalization that entity names get. They are never
corrected, and an error lists the nearest ones.
"""

from __future__ import annotations

import difflib
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from functools import cache
from types import MappingProxyType

from resolvekit.core.errors import (
    AmbiguousGroupError,
    GroupCoverageError,
    GroupNotFoundError,
    UnknownGroupSourceError,
)
from resolvekit.core.groups.catalogue import (
    GroupDefinition,
    Member,
    load_catalogue,
)
from resolvekit.core.util.normalization import TextNormalizer

_SUGGESTIONS = 3

_normalize = TextNormalizer().normalize


@dataclass(frozen=True, slots=True)
class _Index:
    """Lookup tables over the catalogue. Text keys are normalized."""

    by_name: Mapping[str, tuple[GroupDefinition, ...]]
    by_entity: Mapping[str, GroupDefinition]
    list_ids_by_source: Mapping[str, frozenset[str]]


@cache
def _index() -> _Index:
    catalogue = load_catalogue()
    by_name: defaultdict[str, list[GroupDefinition]] = defaultdict(list)
    by_entity: dict[str, GroupDefinition] = {}
    for group in catalogue.groups:
        for name in {_normalize(name) for name in (group.name, *group.names)}:
            by_name[name].append(group)
        for entity_id in (group.id, *group.entities):
            by_entity[entity_id] = group

    publisher_names = {
        publisher.name: (publisher.name, *publisher.aliases)
        for publisher in catalogue.publishers
    }
    sources: defaultdict[str, set[str]] = defaultdict(set)
    for published in catalogue.lists:
        publishers = publisher_names[published.publisher]
        titles = (published.id, published.name, *published.names)
        both = (f"{publisher} {title}" for publisher in publishers for title in titles)
        for name in (*publishers, *titles, *both):
            sources[_normalize(name)].add(published.id)

    return _Index(
        by_name={name: tuple(groups) for name, groups in by_name.items()},
        by_entity=by_entity,
        list_ids_by_source={name: frozenset(ids) for name, ids in sources.items()},
    )


@cache
def _groups_by_member() -> Mapping[str, tuple[GroupDefinition, ...]]:
    by_member: defaultdict[str, list[GroupDefinition]] = defaultdict(list)
    for group in load_catalogue().groups:
        for key in {member.key for member in group.members}:
            by_member[key].append(group)
    return {key: tuple(groups) for key, groups in by_member.items()}


def _list_ids(source: str) -> frozenset[str]:
    """Return the IDs of the lists that a source names, or none if it is unknown."""
    return _index().list_ids_by_source.get(_normalize(source), frozenset())


def _named(name: str) -> tuple[GroupDefinition, ...]:
    """Return the groups with this ID or name."""
    index = _index()
    group = index.by_entity.get(name)
    return (group,) if group else index.by_name.get(_normalize(name), ())


def _publishers(groups: Iterable[GroupDefinition]) -> tuple[str, ...]:
    return tuple(sorted({group.list.publisher for group in groups}))


def _nearest(name: str, groups: Iterable[GroupDefinition]) -> tuple[str, ...]:
    """Return the names of the groups closest to a name that none of them has."""
    names = {
        _normalize(text): group.name
        for group in groups
        for text in (*group.names, group.name)
    }
    close = difflib.get_close_matches(_normalize(name), names, n=_SUGGESTIONS)
    return tuple(dict.fromkeys(names[text] for text in close))


def find_groups(
    name: str | None = None, *, source: str | None = None
) -> tuple[GroupDefinition, ...]:
    """Return every group with a name, from a source, or both.

    Args:
        name: Name or ID of the group. None means any.
        source: Publisher or list, by any of its names, or both together, such as
            ``"World Bank income groups"``. None means any.

    Raises:
        UnknownGroupSourceError: If no publisher or list has the source's name.
        GroupNotFoundError: If no group has the name, or none in the source.
    """
    catalogue = load_catalogue()
    named = catalogue.groups if name is None else _named(name)
    if source is None:
        pool = catalogue.groups
        found = named
    else:
        list_ids = _list_ids(source)
        if not list_ids:
            raise UnknownGroupSourceError(
                source,
                available=_publishers(named or catalogue.groups),
                name=name if named else None,
            )
        pool = tuple(group for group in catalogue.groups if group.list.id in list_ids)
        found = tuple(group for group in named if group.list.id in list_ids)
    if name is not None and not found:
        raise GroupNotFoundError(
            f"no group is named {name!r}" + (f" in {source!r}" if source else ""),
            name=name,
            source=source,
            suggestions=_nearest(name, pool),
            sources=_publishers(named),
        )
    return found


def get_group(name: str, *, source: str | None = None) -> GroupDefinition:
    """Return the one group with a name.

    When several groups have the name, the one in a list marked ``default`` is
    returned.

    Args:
        name: Name or ID of the group.
        source: Publisher or list, as in ``find_groups``.

    Raises:
        UnknownGroupSourceError: If no publisher or list has the source's name.
        GroupNotFoundError: If no group has the name, or none in the source.
        AmbiguousGroupError: If several groups remain.
    """
    found = find_groups(name, source=source)
    if len(found) == 1:
        return found[0]
    defaults = [group for group in found if group.list.default]
    if len(defaults) == 1:
        return defaults[0]
    raise AmbiguousGroupError(
        name,
        source=source,
        choices=[(group.id, group.list.publisher, group.list.name) for group in found],
    )


def group_for_entity(entity_id: str) -> GroupDefinition | None:
    """Return the group that a record in the packs stands for.

    A region that a group only gives a definition of does not count.
    """
    return _index().by_entity.get(entity_id)


def members_on(group: GroupDefinition, as_of: date | None = None) -> tuple[Member, ...]:
    """Return the members of a group on a date.

    Args:
        group: The group.
        as_of: The date. None means today. A fixed group has the same members on
            every date.

    Raises:
        GroupCoverageError: If the list does not go back to the date.
    """
    published = group.list
    if published.fixed:
        return group.members
    if (
        as_of is not None
        and published.history_from is not None
        and as_of < published.history_from
    ):
        raise GroupCoverageError(
            group.name,
            publisher=published.publisher,
            as_of=as_of,
            history_from=published.history_from,
        )
    day = as_of or date.today()
    return tuple(member for member in group.members if member.holds_on(day))


def groups_of(
    member: str, *, source: str | None = None, as_of: date | None = None
) -> tuple[GroupDefinition, ...]:
    """Return the groups that hold a member on a date.

    Lists that do not go back to the date are left out.

    Args:
        member: Entity ID, or the publisher's code for a line that no pack has.
        source: Publisher or list, as in ``find_groups``.
        as_of: The date. None means today.

    Raises:
        UnknownGroupSourceError: If no publisher or list has the source's name.
    """
    list_ids = _list_ids(source) if source is not None else None
    if source is not None and not list_ids:
        raise UnknownGroupSourceError(
            source, available=_publishers(load_catalogue().groups)
        )
    held = []
    for group in _groups_by_member().get(member, ()):
        published = group.list
        if list_ids is not None and published.id not in list_ids:
            continue
        start = published.history_from
        if not published.fixed and as_of and start and as_of < start:
            continue
        if any(line.key == member for line in members_on(group, as_of)):
            held.append(group)
    return tuple(held)


@cache
def publisher_labels(publisher: str) -> Mapping[str, str]:
    """Map a publisher's own names for members to their keys.

    The names are normalized. A key is an entity ID, or the publisher's code for a
    line that no pack has. The OECD's "congo" gives ``country/COG``.
    """
    return MappingProxyType(
        {
            _normalize(member.label): member.key
            for group in load_catalogue().groups
            if group.list.publisher == publisher
            for member in group.members
            if member.label is not None
        }
    )
