"""Read the groups in the user's own data from the ``member_of`` links in its packs."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import date, datetime
from typing import TYPE_CHECKING, Never

from resolvekit.core.groups.catalogue import (
    GroupDefinition,
    Member,
    PublishedList,
    Publisher,
    load_catalogue,
)
from resolvekit.core.groups.lookup import (
    GroupIndex,
    positions_by_name,
    shipped_groups,
)
from resolvekit.core.linking.retired import RetiredRecords

if TYPE_CHECKING:
    from resolvekit.core.model import RelationRecord
    from resolvekit.core.store import EntityStore

_RELATION = "member_of"


def index_with_user_links(
    stores: Mapping[str, EntityStore], *, publishers: Mapping[str, str]
) -> GroupIndex:
    """Return the shipped groups together with the groups in the user's own data.

    A link to a shipped group adds a member to it. The entity that any other link
    points to is a group of its own. If a link has a date that cannot be read,
    reading the date of that member raises ``ValueError``.

    Args:
        stores: The store of each pack.
        publishers: Name to give as the publisher of each pack's groups. A pack that
            is left out gives its ID.
    """
    shipped = shipped_groups()
    links = {
        pack_id: store.user_relations(_RELATION)
        for pack_id, store in sorted(stores.items())
    }
    if not any(links.values()):
        return shipped
    retired = RetiredRecords(stores.values())
    linked = {link.target_id for rows in links.values() for _, link in rows}
    current = {one: retired.replacement_of(one) or one for one in linked}
    targets = {*current.values()}
    held = {
        pack_id: store.entity_types_by_id(targets) for pack_id, store in stores.items()
    }
    added: defaultdict[str, list[Member]] = defaultdict(list)
    own: defaultdict[tuple[str, str], list[Member]] = defaultdict(list)
    for pack_id, rows in links.items():
        for entity_id, link in rows:
            member = _member(entity_id, link)
            target = current[link.target_id]
            if known := shipped.for_entity(target):
                added[known[0].id].append(member)
                continue
            # A link means the entity in its own pack before one in another.
            owners = [pack_id] if target in held[pack_id] else []
            owners = owners or [other for other in links if target in held[other]]
            for owner in owners or [pack_id]:
                own[owner, target].append(member)
    publisher_of = {pack_id: publishers.get(pack_id, pack_id) for pack_id in links}
    published = [
        group._replace(added=tuple(added[group.id])) if group.id in added else group
        for group in shipped.groups
    ]
    own_groups = [
        _own_group(
            target,
            tuple(members),
            pack_id=pack_id,
            publisher=publisher_of[pack_id],
            store=stores[pack_id],
        )
        for (pack_id, target), members in sorted(own.items())
    ]
    catalogue = load_catalogue()
    shipped_names = {publisher.name for publisher in catalogue.publishers}
    names = dict(catalogue.names)
    own_names = positions_by_name(
        (group.all_names for group in own_groups), start=len(published)
    )
    for name, positions in own_names.items():
        names[name] = f"{names.get(name, '')} {positions}"
    return GroupIndex(
        (*published, *own_groups),
        (
            *catalogue.publishers,
            *(Publisher(name, ()) for name in {*publisher_of.values()} - shipped_names),
        ),
        names=names,
    )


class _UnreadableMember(Member):
    """A member by a link whose dates cannot be read. Reading one raises an error.

    The calls that need no date of this link still work.
    """

    __slots__ = ("_link",)

    def __init__(self, entity_id: str, link: RelationRecord) -> None:
        self.entity_id = entity_id
        self.label = self.code = None
        self._link = link

    def _raise(self) -> Never:
        link = self._link
        dates = " and ".join(
            repr(text) for text in (link.valid_from, link.valid_until) if text
        )
        raise ValueError(
            f"the {_RELATION!r} link from {self.entity_id!r} to {link.target_id!r} has "
            f"the date {dates}, which is no ISO date such as '2010-01-31'"
        )

    valid_from = property(_raise)
    valid_until = property(_raise)


def _member(entity_id: str, link: RelationRecord) -> Member:
    try:
        return Member(entity_id, _day(link.valid_from), _day(link.valid_until))
    except ValueError:
        return _UnreadableMember(entity_id, link)


def _day(text: str | None) -> date | None:
    """Return the day of an ISO date or datetime."""
    if not text:
        return None
    # The stores compare dates as text, so "2010" is the start of the year there.
    start = {4: f"{text}-01-01", 7: f"{text}-01"}.get(len(text), text)
    return datetime.fromisoformat(start).date()


def _own_group(
    entity_id: str,
    members: tuple[Member, ...],
    *,
    pack_id: str,
    publisher: str,
    store: EntityStore,
) -> GroupDefinition:
    record = store.get_entity(entity_id)
    return GroupDefinition(
        id=entity_id,
        list=PublishedList(
            id=pack_id,
            publisher=publisher,
            name="",
            names=(),
            fixed=record is not None and bool(record.attributes.get("snapshot")),
            shipped=False,
        ),
        code=None,
        name=record.canonical_name if record else entity_id,
        names=tuple(name.value for name in record.names) if record else (),
        defines=None,
        entities=(),
        added=members,
    )
