"""The shipped groups, as the geo constraints read them.

``core.groups`` is imported on first use, because most queries need no group.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import TYPE_CHECKING, NamedTuple
from weakref import WeakKeyDictionary

if TYPE_CHECKING:
    from collections.abc import Mapping

    from resolvekit.core.groups import GroupDefinition, GroupIndex, Member
    from resolvekit.core.store import EntityStore


class GroupScope(NamedTuple):
    """A group on one date.

    Attributes:
        ids: The ID of the group and of the records that are the same thing.
        members: Entity IDs of the members.
    """

    ids: tuple[str, ...]
    members: frozenset[str]


class _StoreMemo(NamedTuple):
    """What was read from one store, which does not change while it is open."""

    user_members: Mapping[str, list[Member]]
    scopes: dict[tuple[str, date | None, date], GroupScope]


_memos: WeakKeyDictionary[EntityStore, _StoreMemo] = WeakKeyDictionary()
# A column of dates can ask for one group on many days.
_MAX_SCOPES = 64


def shipped_groups() -> GroupIndex:
    """Return the index of the groups that come with resolvekit."""
    from resolvekit.core.groups import shipped_groups as read_groups

    return read_groups()


def group_scope(
    group: GroupDefinition, *, as_of: date | None, store: EntityStore
) -> GroupScope:
    """Read the members of a shipped group on a date. None means today.

    As in ``Resolver.group()``, a ``member_of`` link in the user's own data adds a
    member.

    Raises:
        GroupCoverageError: If the list does not go back to the date.
    """
    memo = _memos.get(store)
    if memo is None:
        memo = _memos[store] = _StoreMemo(_members_by_target(store), {})
    # A new day changes who is a member today.
    key = (group.id, as_of, date.today())
    scope = memo.scopes.get(key)
    if scope is None:
        scope = _read_scope(group, as_of, memo.user_members)
        if len(memo.scopes) >= _MAX_SCOPES:
            memo.scopes.clear()
        memo.scopes[key] = scope
    return scope


def _read_scope(
    group: GroupDefinition,
    as_of: date | None,
    user_members: Mapping[str, list[Member]],
) -> GroupScope:
    from resolvekit.core.groups import members_on

    day = as_of or date.today()
    ids = (group.id, *group.entities)
    added = (member for eid in ids for member in user_members.get(eid, ()))
    members = (
        *members_on(group, as_of),
        *(member for member in added if group.list.fixed or member.holds_on(day)),
    )
    return GroupScope(
        ids, frozenset(member.entity_id for member in members if member.entity_id)
    )


def _members_by_target(store: EntityStore) -> Mapping[str, list[Member]]:
    from resolvekit.core.groups import Member

    links: defaultdict[str, list[Member]] = defaultdict(list)
    for entity_id, link in store.user_relations("member_of"):
        start, end = (
            date.fromisoformat(text) if text else None
            for text in (link.valid_from, link.valid_until)
        )
        links[link.target_id].append(Member(entity_id, start, end))
    return dict(links)
