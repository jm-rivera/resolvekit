"""Read the groups in the user's own data from the ``member_of`` links in its packs."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING

from resolvekit.core.groups.catalogue import (
    GroupDefinition,
    Member,
    PublishedList,
    Publisher,
    load_catalogue,
)
from resolvekit.core.groups.lookup import GroupIndex, shipped_groups

if TYPE_CHECKING:
    from resolvekit.core.model import RelationRecord
    from resolvekit.core.store import EntityStore

_RELATION = "member_of"


def index_with_user_links(
    stores: Mapping[str, EntityStore], *, publishers: Mapping[str, str]
) -> GroupIndex:
    """Return the shipped groups together with the groups in the user's own data.

    A link to a shipped group adds a member to it. The entity that any other link
    points to is a group of its own.

    Args:
        stores: The store of each pack.
        publishers: Name to give as the publisher of each pack's groups. A pack that
            is left out gives its ID.

    Raises:
        ValueError: If a link has a date that is no ISO day.
    """
    shipped = shipped_groups()
    links = {
        pack_id: store.user_relations(_RELATION)
        for pack_id, store in sorted(stores.items())
    }
    if not any(links.values()):
        return shipped
    targets = {link.target_id for rows in links.values() for _, link in rows}
    held = {
        pack_id: store.entity_types_by_id(targets) for pack_id, store in stores.items()
    }
    added: defaultdict[str, list[Member]] = defaultdict(list)
    own: defaultdict[tuple[str, str], list[Member]] = defaultdict(list)
    for pack_id, rows in links.items():
        for entity_id, link in rows:
            member = _member(entity_id, link)
            target = link.target_id
            if known := shipped.for_entity(target):
                added[known[0].id].append(member)
                continue
            # A link means the entity in its own pack before one in another.
            owners = [pack_id] if target in held[pack_id] else []
            owners = owners or [other for other in links if target in held[other]]
            for owner in owners or [pack_id]:
                own[owner, target].append(member)
    names = {pack_id: publishers.get(pack_id, pack_id) for pack_id in links}
    return GroupIndex(
        (
            *(
                replace(group, added=tuple(added[group.id]))
                if group.id in added
                else group
                for group in shipped.groups
            ),
            *(
                _own_group(
                    target,
                    tuple(members),
                    pack_id=pack_id,
                    publisher=names[pack_id],
                    store=stores[pack_id],
                )
                for (pack_id, target), members in sorted(own.items())
            ),
        ),
        (
            *load_catalogue().publishers,
            *(Publisher(name, ()) for name in set(names.values())),
        ),
    )


def _member(entity_id: str, link: RelationRecord) -> Member:
    def read(text: str | None) -> date | None:
        if not text:
            return None
        # The stores compare dates as text, so "2010" is the start of the year there.
        start = {4: f"{text}-01-01", 7: f"{text}-01"}.get(len(text), text)
        try:
            return date.fromisoformat(start)
        except ValueError:
            raise ValueError(
                f"the {_RELATION!r} link from {entity_id!r} to {link.target_id!r} has "
                f"the date {text!r}, which is no ISO day such as '2010-01-31'"
            ) from None

    return Member(entity_id, read(link.valid_from), read(link.valid_until))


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
        rows=(),
        added=members,
    )
