"""The groups that one runner knows, for its constraints and for its resolver."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import date
from functools import cached_property
from typing import TYPE_CHECKING, NamedTuple

from resolvekit._core.errors import AmbiguousGroupError
from resolvekit._core.linking.containment import (
    COUNTRY_TYPE,
    HIERARCHY_TYPES,
    PLACE_TYPES,
    REGION_TYPES,
)
from resolvekit._core.linking.retired import RetiredRecords
from resolvekit._core.store import EntityStore
from resolvekit._core.util.lookup_input import without_lone_surrogates
from resolvekit._core.util.normalization import NormalizationError, TextNormalizer

if TYPE_CHECKING:
    from resolvekit._core.groups import GroupDefinition, GroupIndex

# A column can hold a different date or parent in each row.
_MAX_CACHED = 256

_normalizer = TextNormalizer()


class Container(NamedTuple):
    """What a reference stands for, if that is not the entity with this very ID.

    Attributes:
        groups: The group. There can be several only when several packs of the user
            hold the ID, and the container is then all of them.
        place: ID of the region, or of the record in the user's own data, that a name
            stands for. None if it stands for a group, or for nothing that has to do
            with groups.
    """

    groups: tuple[GroupDefinition, ...] = ()
    place: str | None = None


class OwnRecords(NamedTuple):
    """The records to which the user's own data gives a name.

    Attributes:
        used: IDs of the records to which a ``contained_in`` or ``member_of`` link in
            the user's data points, and of the ones that stand for a published group.
        empty: IDs of the records that contain nothing, except countries.
    """

    used: frozenset[str] = frozenset()
    empty: frozenset[str] = frozenset()


class LoadedGroups:
    """The shipped groups and the groups in the data of one runner.

    Nothing is read before the first use, and ``core.groups`` is imported only then,
    because most queries need no group. Everything read is kept, because the stores
    do not change while they are open.
    """

    def __init__(
        self,
        stores: Mapping[str, EntityStore],
        *,
        publishers: Mapping[str, str] | None = None,
    ) -> None:
        """Create the reader.

        Args:
            stores: The store of each pack.
            publishers: Name to give as the publisher of the groups in each pack.
                None gives the pack IDs.
        """
        self._stores = stores
        self._retired = RetiredRecords(stores.values())
        self._publishers = publishers or {}
        self._containers: dict[str, Container] = {}
        self._members: dict[
            tuple[int, date | None, date], tuple[GroupDefinition, frozenset[str]]
        ] = {}
        self._member_sets: dict[frozenset[str], frozenset[str]] = {}
        self._linked: dict[tuple[str, date], frozenset[str]] = {}

    @cached_property
    def index(self) -> GroupIndex:
        """Every group, with the members that the user's own links add."""
        from resolvekit._core.groups import index_with_user_links

        return index_with_user_links(self._stores, publishers=self._publishers)

    def container(self, reference: str) -> Container:
        """Return what the ID or the name of a container stands for.

        An ID stands for its entity, which can be a group.

        A name in the user's own data stands for the record that has it, if a
        ``contained_in`` or ``member_of`` link in that data points to the record. A
        record with nothing in it is no container, and leaves its name to the packs.
        If the name belongs to several such records, it stands for the one that is a
        continent or a subregion, or for none of them.

        Any other name stands for the group that ``GroupIndex.get`` returns for it. If
        that group defines a region which the packs hold under the name, and the region
        has all of the group's members there, the name stands for the region. The
        region can have more: the UN's Europe leaves out Kosovo. If several groups
        have the name, it stands for the one place with this name that has some of
        their members. If no group has it, it stands for the one region that has it, and
        a continent or subregion comes first.

        A name that nothing has stands for what it stands for without "the" and words
        for members: "the ASEAN countries" is "ASEAN".

        A country keeps its name. ``WTO`` is the group, although the packs hold an
        organization with that name.

        Raises:
            AmbiguousGroupError: If several groups have the name, and no place has any
                of their members.
            ValueError: If a link in the user's data to a group with this name has a
                date that cannot be read.
        """
        found = self._containers.get(reference)
        if found is None:
            text = without_lone_surrogates(reference)
            found = self._find_container(self.group_id(text))
            if len(self._containers) >= _MAX_CACHED:
                self._containers.clear()
            self._containers[reference] = found
        return found

    def group_id(self, reference: str) -> str:
        """Return the ID of the group that replaced a retired ID, or the reference.

        A retired ID such as "OSCE" can also be the name of a group.
        """
        replacement = self._retired.replacement_of(reference)
        if replacement is not None and self.index.for_entity(replacement):
            return replacement
        return reference

    def _find_container(self, reference: str) -> Container:
        if types := self._types({reference}):
            return self._entity_container(reference, types[reference])
        return self._named_container(reference)

    def _entity_container(self, entity_id: str, types: set[str]) -> Container:
        if types <= PLACE_TYPES and not self._links_to({entity_id}, "member_of"):
            # An ordinary place, for which the groups need not be loaded.
            return Container()
        if self._is_unknown({entity_id}):
            return Container()
        if found := self.index.for_entity(entity_id):
            return Container(found)
        named = self.index.named(entity_id)
        if not named or self._links_to({entity_id}, "contained_in"):
            return Container()
        return Container((self.index.get(entity_id),))

    def own_records(self, name: str) -> OwnRecords:
        """Return the records to which the user's own data gives a name."""
        # Without ``core.groups``, because this is read for every name.
        try:
            key = _normalizer.normalize(name)
        except NormalizationError:
            return OwnRecords()
        named = {
            entity_id
            for store in self._stores.values()
            for entity_id in store.lookup_user_name_exact(key)
        }
        if not named:
            return OwnRecords()
        types = self._types(named)
        used = {
            one
            for one in named
            if one in self._own_places
            or self._entity_container(one, types.get(one, set())).groups
        }
        empty = {
            one
            for one in named - used
            if COUNTRY_TYPE not in types.get(one, ())
            and not self._links_to({one}, "contained_in")
        }
        return OwnRecords(frozenset(used), frozenset(empty))

    @cached_property
    def _own_places(self) -> frozenset[str]:
        """The IDs to which a ``contained_in`` link in the user's own data points."""
        return frozenset(
            self._retired.replacement_of(link.target_id) or link.target_id
            for store in self._stores.values()
            for _, link in store.user_relations("contained_in")
        )

    def _own_container(self, chosen: frozenset[str]) -> Container:
        """Return what a name of these records in the user's own data stands for."""
        types = self._types({*chosen})
        if len(chosen) > 1:
            chosen = frozenset(one for one in chosen if types[one] & HIERARCHY_TYPES)
        if len(chosen) != 1:
            return Container()
        (record,) = chosen
        groups = self._entity_container(record, types.get(record, set())).groups
        return Container(groups, place=None if groups else record)

    def _named_container(self, name: str) -> Container:
        from resolvekit._core.groups.lookup import with_shorter_names

        for form in with_shorter_names(name):
            if (found := self._with_name(form)) is not None:
                return found
        return Container()

    def _with_name(self, name: str) -> Container | None:
        """Return what a name stands for. None if no group and no record has it."""
        from resolvekit._core.groups.lookup import name_key

        own = self.own_records(name)
        if own.used:
            return self._own_container(own.used)

        key = name_key(name)
        records = {
            entity_id
            for store in self._stores.values()
            for entity_id in (store.lookup_name_exact(key) if key else ())
        } - own.empty
        if records and self._is_unknown({name, *records}):
            return self._only_region(records)
        if found := self.index.for_entity(name):
            return Container(found)

        named = self.index.named(name)
        if records.isdisjoint(group.defines for group in named):
            # The packs can hold several records of one group, and an organization
            # with its name, such as the institutions of the European Union.
            groups = {self.index.for_entity(record) for record in records} - {()}
            if groups:
                return Container(groups.pop()) if len(groups) == 1 else Container()
            if not named or any(
                COUNTRY_TYPE in types for types in self._types(records).values()
            ):
                return self._only_region(records) if named or records else None

        return self._group_or_region(name, named, records)

    def _only_region(self, records: set[str]) -> Container:
        """Return the region that ``within`` takes for a name that means no group."""
        types = self._types(records)
        regions = [one for one in records if types[one] & HIERARCHY_TYPES]
        chosen = regions or [*records]
        if len(chosen) != 1 or types[chosen[0]].isdisjoint(REGION_TYPES):
            return Container()
        return Container(place=chosen[0])

    def _group_or_region(
        self, name: str, named: tuple[GroupDefinition, ...], records: set[str]
    ) -> Container:
        """Choose between the group with a name and a place in the packs with it."""
        try:
            group = self.index.get(name)
        except AmbiguousGroupError:
            members = {member.entity_id for one in named for member in one.members}
            places = [one for one in records if members & self.inside(one)]
            if len(places) != 1:
                raise
            return Container(place=places[0])
        if group.defines in records:
            members = {one.entity_id for one in group.members if one.entity_id}
            if self._types(members).keys() <= self.inside(group.defines):
                return Container(place=group.defines)
        return Container((group,))

    def _is_unknown(self, references: set[str]) -> bool:
        """Whether no group has these IDs and names, without reading the user's links."""
        from resolvekit._core.groups import shipped_groups

        return not any(map(shipped_groups().named, references)) and not self._links_to(
            references, "member_of"
        )

    def linked_across_packs(self, place: str, as_of: date | None) -> frozenset[str]:
        """Return ``inside(place)`` on a date if the user's links can cross packs.

        A constraint reads the links of one pack, and the user's data can put the
        countries of that pack in a place of another. None as the date means today.
        """
        if len(self._stores) < 2 or not self._own_places:
            return frozenset()
        key = (place, as_of or date.today())
        found = self._linked.get(key)
        if found is None:
            if len(self._linked) >= _MAX_CACHED:
                self._linked.clear()
            found = self._linked[key] = frozenset(self.inside(*key))
        return found

    def inside(self, place: str, as_of: date | None = None) -> set[str]:
        """Return the countries in a place and the regions between.

        What is below a country is left out, so this reads little also with large packs.
        None as the date reads the links of every date.
        """
        found: set[str] = set()
        level = {place}
        while level:
            level = self._links_to(level, "contained_in", as_of) - found
            found |= level
            types = self._types(level)
            level = {one for one in level if COUNTRY_TYPE not in types.get(one, ())}
        return found

    def _links_to(
        self, targets: set[str], relation_type: str, as_of: date | None = None
    ) -> set[str]:
        """Return the IDs that any store links to one of the targets."""
        targets = targets.union(*map(self._retired.former_ids, targets))
        return {
            source
            for store in self._stores.values()
            for sources in store.bulk_get_reverse_relations(
                targets, relation_type, as_of=as_of
            ).values()
            for source in sources
        }

    def _types(self, entity_ids: set[str]) -> dict[str, set[str]]:
        """Return the types of each ID. Two packs can hold one ID."""
        found: defaultdict[str, set[str]] = defaultdict(set)
        for store in self._stores.values():
            for entity_id, kind in store.entity_types_by_id(entity_ids).items():
                found[entity_id].add(kind)
        return found

    def member_ids(self, group: GroupDefinition, as_of: date | None) -> frozenset[str]:
        """Return the entity IDs of a group's members on a date. None means today.

        Raises:
            GroupCoverageError: If the list does not go back to the date.
        """
        # A group from another resolver can have other members and the same ID, so the
        # key is the object, which the entry keeps alive. A new day changes who is a
        # member today.
        key = (id(group), as_of, date.today())
        cached = self._members.get(key)
        if cached is None:
            from resolvekit._core.groups import members_on

            members = frozenset(
                member.entity_id
                for member in members_on(group, as_of)
                if member.entity_id is not None
            )
            if len(self._members) >= _MAX_CACHED:
                self._members.clear()
                self._member_sets.clear()
            # A group has the same members on most dates.
            members = self._member_sets.setdefault(members, members)
            cached = self._members[key] = (group, members)
        return cached[1]
