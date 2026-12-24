"""The groups that one runner knows, for its constraints and for its resolver."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from functools import cached_property
from typing import TYPE_CHECKING

from resolvekit.core.store import EntityStore

if TYPE_CHECKING:
    from resolvekit.core.groups import GroupDefinition, GroupIndex

# A column can hold a different date or parent in each row.
_MAX_CACHED = 256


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
        self._publishers = publishers or {}
        self._containers: dict[str, tuple[GroupDefinition, ...]] = {}
        self._members: dict[
            tuple[int, date | None, date], tuple[GroupDefinition, frozenset[str]]
        ] = {}

    @cached_property
    def index(self) -> GroupIndex:
        """Every group, with the members that the user's own links add."""
        from resolvekit.core.groups import index_with_user_links

        return index_with_user_links(self._stores, publishers=self._publishers)

    def containers(self, reference: str) -> tuple[GroupDefinition, ...]:
        """Return the group that a container's ID or name stands for.

        The name of a region that publishers define, such as "Africa", stands for the
        region. Any other name stands for a group if one of the records that have it is
        the group, or if nothing is contained in any of them. "WTO" is therefore the
        group, although the packs hold an organization with that name. There can be several groups only when several packs of the
        user hold the ID, and the container is then all of them.

        Raises:
            AmbiguousGroupError: If several groups have the name.
        """
        found = self._containers.get(reference)
        if found is None:
            found = self._find_containers(reference)
            if len(self._containers) >= _MAX_CACHED:
                self._containers.clear()
            self._containers[reference] = found
        return found

    def _find_containers(self, reference: str) -> tuple[GroupDefinition, ...]:
        from resolvekit.core.groups.lookup import name_key, shipped_groups

        stores = self._stores.values()
        records = {reference}
        held = any(store.get_entity(reference) is not None for store in stores)
        if not held:
            key = name_key(reference)
            records = {
                entity_id
                for store in stores
                for entity_id in (store.lookup_name_exact(key) if key else ())
            }
        shipped = shipped_groups()
        if (
            records
            and not any(map(shipped.named, (reference, *records)))
            and not any(
                store.bulk_get_reverse_relations(records, "member_of")
                for store in stores
            )
        ):
            # An ordinary place, which needs none of the links in the user's data.
            return ()
        if found := self.index.for_entity(reference):
            return found
        if any(group.defines in records for group in self.index.named(reference)):
            return ()
        if not held:
            # The packs can hold several records of one group, and an organization
            # with its name, such as the institutions of the European Union.
            groups = {self.index.for_entity(record) for record in records} - {()}
            if groups:
                return groups.pop() if len(groups) == 1 else ()
        if not self.index.named(reference) or any(
            store.bulk_get_reverse_relations(records, "contained_in")
            for store in stores
        ):
            return ()
        return (self.index.get(reference),)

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
            from resolvekit.core.groups import members_on

            members = frozenset(
                member.entity_id
                for member in members_on(group, as_of)
                if member.entity_id is not None
            )
            if len(self._members) >= _MAX_CACHED:
                self._members.clear()
            cached = self._members[key] = (group, members)
        return cached[1]
