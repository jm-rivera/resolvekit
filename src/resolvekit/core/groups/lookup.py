"""Find groups by name, source, entity and member.

Names match exactly after the normalization that entity names get. They are never
corrected, and an error lists the nearest ones.
"""

from __future__ import annotations

import difflib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from datetime import date
from functools import cache, cached_property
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
    PublishedList,
    Publisher,
    load_catalogue,
)
from resolvekit.core.util.normalization import NormalizationError, TextNormalizer

_SUGGESTIONS = 3
# A longer name gives way to a shorter one in the call that opens a group.
_LONG_NAME = 30

_normalizer = TextNormalizer()


def name_key(text: str) -> str:
    """Return the key that a name is compared by. Empty if it has none."""
    try:
        return _normalizer.normalize(text)
    except NormalizationError:
        return ""


class GroupIndex:
    """Lookup tables over a set of groups, which must not change."""

    def __init__(
        self, groups: Iterable[GroupDefinition], publishers: Iterable[Publisher]
    ) -> None:
        self.groups = tuple(groups)
        self._names_of_publisher = {
            publisher.name: (publisher.name, *publisher.aliases)
            for publisher in publishers
        }
        by_name: defaultdict[str, list[GroupDefinition]] = defaultdict(list)
        by_entity: defaultdict[str, list[GroupDefinition]] = defaultdict(list)
        for group in self.groups:
            for name in {name_key(name) for name in (group.name, *group.names)}:
                by_name[name].append(group)
            for entity_id in (group.id, *group.entities):
                by_entity[entity_id].append(group)
        self._by_name = {name: tuple(found) for name, found in by_name.items()}
        self._by_entity = {key: tuple(found) for key, found in by_entity.items()}
        self._placements: dict[
            str, Mapping[str, tuple[tuple[Member, GroupDefinition], ...]]
        ] = {}

    @cached_property
    def _list_ids_by_source(self) -> Mapping[str, set[str]]:
        sources: defaultdict[str, set[str]] = defaultdict(set)
        for published in {group.list.id: group.list for group in self.groups}.values():
            publishers = self._names_of_publisher[published.publisher]
            titles = (published.id, published.name, *published.names)
            both = (f"{one} {title}" for one in publishers for title in titles)
            for name in (*publishers, *titles, *both):
                sources[name_key(name)].add(published.id)
        return sources

    @cached_property
    def _by_member(self) -> Mapping[str, tuple[GroupDefinition, ...]]:
        by_member: defaultdict[str, list[GroupDefinition]] = defaultdict(list)
        for group in self.groups:
            for key in {member.key for member in group.members}:
                by_member[key].append(group)
        return {key: tuple(groups) for key, groups in by_member.items()}

    @cached_property
    def _groups_by_publisher(self) -> Counter[str]:
        return Counter(group.list.publisher for group in self.groups)

    def for_entity(self, entity_id: str) -> tuple[GroupDefinition, ...]:
        """Return the group that a record in the packs stands for.

        A region that a group only gives a definition of does not count. There can be
        several groups only when several packs of the user hold the ID.
        """
        return self._by_entity.get(entity_id, ())

    def named(self, name: str) -> tuple[GroupDefinition, ...]:
        """Return the groups with this ID, or else with this name."""
        return self.for_entity(name) or self._by_name.get(name_key(name), ())

    def holding(self, key: str) -> tuple[GroupDefinition, ...]:
        """Return the groups that have a member with this key on any date."""
        return self._by_member.get(key, ())

    def placements(
        self, list_id: str
    ) -> Mapping[str, tuple[tuple[Member, GroupDefinition], ...]]:
        """Map the key of each member of a list to its periods and their groups."""
        placed = self._placements.get(list_id)
        if placed is None:
            by_key: defaultdict[str, list[tuple[Member, GroupDefinition]]]
            by_key = defaultdict(list)
            for group in self.groups:
                if group.list.id == list_id:
                    for member in group.members:
                        by_key[member.key].append((member, group))
            placed = {key: tuple(found) for key, found in by_key.items()}
            self._placements[list_id] = placed
        return placed

    @property
    def member_keys(self) -> set[str]:
        """The keys of every member of every group."""
        return set(self._by_member)

    def lists(self, source: str) -> tuple[PublishedList, ...]:
        """Return the lists that a source names. See ``find``.

        Raises:
            UnknownGroupSourceError: If no publisher or list has the source's name.
        """
        list_ids = self._source_ids(source, available=self.groups)
        lists = {group.list.id: group.list for group in self.groups}
        return tuple(one for list_id, one in lists.items() if list_id in list_ids)

    def source_of(self, published: PublishedList) -> str:
        """Return a source that names this list and no other."""
        alone = self._list_ids_by_source[name_key(published.label)] == {published.id}
        return published.label if alone else published.id

    def _source_ids(
        self,
        source: str,
        *,
        available: Iterable[GroupDefinition],
        name: str | None = None,
    ) -> set[str]:
        list_ids = self._list_ids_by_source.get(name_key(source))
        if not list_ids:
            raise UnknownGroupSourceError(
                source, available=_publishers(available), name=name
            )
        return list_ids

    def find(
        self,
        name: str | None = None,
        *,
        source: str | None = None,
        member: str | None = None,
    ) -> tuple[GroupDefinition, ...]:
        """Return the groups with a name, from a source and with a member.

        Lists marked ``default`` come first, then the publishers with most groups.

        Args:
            name: Name or ID of the group. None means any.
            source: Publisher or list, by any of its names, or both together, such as
                ``"World Bank income groups"``. None means any.
            member: Entity ID that belongs to the group on any date, or the
                publisher's code for a line that no pack has. None means any.

        Raises:
            UnknownGroupSourceError: If no publisher or list has the source's name.
            GroupNotFoundError: If no group has the name, or none in the source.
        """
        named = self.groups if name is None else self.named(name)
        pool, found = self.groups, named
        if source is not None:
            list_ids = self._source_ids(
                source,
                available=named or self.groups,
                name=name if named else None,
            )
            pool = tuple(group for group in self.groups if group.list.id in list_ids)
            found = tuple(group for group in named if group.list.id in list_ids)
        if name is not None and not found:
            raise GroupNotFoundError(
                f"no group is named {name!r}" + (f" in {source!r}" if source else ""),
                name=name,
                source=source,
                suggestions=_nearest(name, pool),
                sources=_publishers(named),
            )
        if member is not None:
            holding = set(map(id, self._by_member.get(member, ())))
            found = tuple(group for group in found if id(group) in holding)
        return tuple(sorted(found, key=self._order))

    def get(self, name: str, *, source: str | None = None) -> GroupDefinition:
        """Return the one group with a name.

        When several shipped lists have the name, the one marked ``default`` is
        returned. A group of the user never gives way to a shipped one, or the other
        way round.

        Args:
            name: Name or ID of the group.
            source: Publisher or list, as in ``find``.

        Raises:
            UnknownGroupSourceError: If no publisher or list has the source's name.
            GroupNotFoundError: If no group has the name, or none in the source.
            AmbiguousGroupError: If several groups remain.
        """
        found = self.find(name, source=source)
        chosen = _single(found)
        if chosen is None:
            raise AmbiguousGroupError(
                name,
                source=source,
                choices=[
                    (group.id, group.list.publisher, group.list.name) for group in found
                ],
                calls=[self.call(group) for group in found],
            )
        return chosen

    def container_named(self, name: str) -> GroupDefinition | None:
        """Return the one group with a name, or None if the name is of a region.

        A region that publishers define, such as "Africa", stands for its geography.

        Raises:
            AmbiguousGroupError: If several groups have the name.
        """
        found = self.named(name)
        if not found or any(group.defines is not None for group in found):
            return None
        return self.get(name)

    def call(self, group: GroupDefinition, *, as_of: date | None = None) -> str:
        """Return the shortest call of ``group()`` that opens a group."""
        published = group.list
        name = group.name
        if len(name) > _LONG_NAME:
            name = min((name, *group.names), key=len)
        attempts = (
            (name, None),
            (name, published.publisher),
            (name, published.label),
            (group.id, None),
            (group.id, published.id),
        )
        name, source = next(
            (one for one in attempts if self._opens(*one, group)), attempts[-1]
        )
        arguments = [json.dumps(name, ensure_ascii=False)]
        if source is not None:
            arguments.append(f"source={json.dumps(source, ensure_ascii=False)}")
        if as_of is not None:
            arguments.append(f'as_of="{as_of}"')
        return f"group({', '.join(arguments)})"

    def _opens(self, name: str, source: str | None, group: GroupDefinition) -> bool:
        found = self.named(name)
        if source is not None:
            list_ids = self._list_ids_by_source.get(name_key(source), ())
            found = tuple(one for one in found if one.list.id in list_ids)
        return _single(found) is group

    def _order(self, group: GroupDefinition) -> tuple[bool, int, str]:
        published = group.list
        size = self._groups_by_publisher[published.publisher]
        return not published.default, -size, published.publisher


def _single(found: tuple[GroupDefinition, ...]) -> GroupDefinition | None:
    """Return the only group, or the default one among shipped groups."""
    if len(found) > 1 and all(group.list.shipped for group in found):
        found = tuple(group for group in found if group.list.default)
    return found[0] if len(found) == 1 else None


def _publishers(groups: Iterable[GroupDefinition]) -> tuple[str, ...]:
    return tuple(sorted({group.list.publisher for group in groups}))


def _nearest(name: str, groups: Iterable[GroupDefinition]) -> tuple[str, ...]:
    """Return the names of the groups closest to a name that none of them has."""
    names = {
        name_key(text): group.name
        for group in groups
        for text in (*group.names, group.name)
    }
    close = difflib.get_close_matches(name_key(name), names, n=_SUGGESTIONS)
    return tuple(dict.fromkeys(names[text] for text in close))


@cache
def shipped_groups() -> GroupIndex:
    """Return the index of the groups that come with resolvekit."""
    catalogue = load_catalogue()
    return GroupIndex(catalogue.groups, catalogue.publishers)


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
        and not published.covers(as_of)
    ):
        raise GroupCoverageError(
            group.name,
            publisher=published.publisher,
            as_of=as_of,
            history_from=published.history_from,
        )
    day = as_of or date.today()
    return tuple(member for member in group.members if member.holds_on(day))


def same_region(one: GroupDefinition, other: GroupDefinition) -> bool:
    """Whether two groups share a name, or are definitions of the same region."""
    if one.defines is not None and one.defines == other.defines:
        return True
    names, others = ({name_key(n) for n in (g.name, *g.names)} for g in (one, other))
    return not names.isdisjoint(others)


@cache
def publisher_labels(publisher: str) -> Mapping[str, str]:
    """Map a publisher's own names for members to their keys.

    The names are normalized. A key is an entity ID, or the publisher's code for a
    line that no pack has. The OECD's "congo" gives ``country/COG``.
    """
    return MappingProxyType(
        {
            name_key(member.label): member.key
            for _, member in _published_by(publisher)
            if member.label is not None
        }
    )


@cache
def publisher_codes(publisher: str) -> Mapping[tuple[str | None, str], str]:
    """Map a publisher's own codes for members to their keys.

    Holds only the codes that the packs lack. Each one is there under its system, if
    that has a name, and under None.
    """
    return MappingProxyType(
        {
            (system, member.code): member.key
            for published, member in _published_by(publisher)
            if member.code is not None
            for system in (None, published.code_system)
        }
    )


@cache
def _agreed_labels() -> Mapping[str, str]:
    """Map the names on which every publisher that uses them agrees to their keys."""
    keys: defaultdict[str, set[str]] = defaultdict(set)
    for publisher in load_catalogue().publishers:
        for label, key in publisher_labels(publisher.name).items():
            keys[label].add(key)
    return {label: found.pop() for label, found in keys.items() if len(found) == 1}


def read_label(text: str, publisher: str | None = None) -> str | None:
    """Return the key of the member that a published list calls by this name.

    Args:
        text: The name, in any case.
        publisher: Reads the lists of this publisher only. None reads every list, and
            ignores a name that means different members to different publishers.
    """
    labels = _agreed_labels() if publisher is None else publisher_labels(publisher)
    return labels.get(name_key(text))


def _published_by(publisher: str) -> Iterator[tuple[PublishedList, Member]]:
    for group in load_catalogue().groups:
        if group.list.publisher == publisher:
            for member in group.members:
                yield group.list, member
