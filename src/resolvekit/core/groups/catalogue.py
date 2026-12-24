"""The group catalogue: its records, and the reader of the shipped file."""

from __future__ import annotations

import hashlib
import importlib.resources
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from functools import cache, cached_property
from typing import Any

# An undated member as its ID, or the fields of ``Member`` with dates as text.
type MemberRow = str | Sequence[str | None]


@dataclass(frozen=True, slots=True)
class Publisher:
    """Who publishes a list, and the other names a user may type for it."""

    name: str
    aliases: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PublishedList:
    """One published list of groups, in one edition.

    Attributes:
        id: Stable ID, such as ``WB.IncomeGroup``.
        publisher: Name of the publisher. For the user's own data, the module or pack.
        name: Name of the list. Empty for the user's own data.
        names: Other names of the list.
        edition: The publisher's edition. None if the publisher states none.
        published: Date the edition came into force, if the publisher states one.
        read: Date on which the source was read. None, like the address and the
            licence, for the user's own data.
        url: Address of the source.
        via: The organization whose copy of the list was read, if it was not the
            publisher's own.
        licence: Licence of the source.
        history_from: First date the list can answer for. None if it answers for
            every date.
        partition: Each member is in one group at most on any date.
        default: The list answers for a name that several lists have.
        fixed: The groups never change, so dates do not apply.
        shipped: The list comes with resolvekit. False for the user's own data.
        code_system: Code system that the ``code`` of the members is in, if the packs
            know it by a name, such as ``oecd:dotstat``.
    """

    id: str
    publisher: str
    name: str
    names: tuple[str, ...]
    edition: str | None = None
    published: date | None = None
    read: date | None = None
    url: str | None = None
    via: str | None = None
    licence: str | None = None
    history_from: date | None = None
    partition: bool = False
    default: bool = False
    fixed: bool = False
    shipped: bool = True
    code_system: str | None = None

    @property
    def label(self) -> str:
        """The publisher and the list, a text that also works as a source."""
        return f"{self.publisher} {self.name}".rstrip()

    @property
    def edition_label(self) -> str:
        """The edition, or the month of reading if the publisher states none."""
        if self.edition or not self.read:
            return self.edition or ""
        return f"read {self.read:%B %Y}"

    def covers(self, as_of: date | None) -> bool:
        """Whether the list can answer for a date. None means today."""
        return (
            self.fixed
            or as_of is None
            or self.history_from is None
            or self.history_from <= as_of
        )


@dataclass(frozen=True, slots=True)
class Member:
    """One member of a group for the period ``[valid_from, valid_until)``.

    Attributes:
        entity_id: ID in the packs. None for a line that no pack has.
        valid_from: First day of membership. None if it began before the list.
        valid_until: First day after membership. None if it has not ended.
        label: The publisher's name, where it differs from the canonical name.
        code: The publisher's code, where the packs do not hold it.
    """

    entity_id: str | None
    valid_from: date | None = None
    valid_until: date | None = None
    label: str | None = None
    code: str | None = None

    @property
    def key(self) -> str:
        """The entity ID, or the publisher's code for a line that no pack has."""
        return self.entity_id or self.code or ""

    def holds_on(self, day: date) -> bool:
        """Whether *day* falls in the period of membership."""
        return (self.valid_from is None or self.valid_from <= day) and (
            self.valid_until is None or day < self.valid_until
        )


@dataclass(frozen=True)
class GroupDefinition:
    """One group of a published list.

    Attributes:
        id: Stable ID, such as ``groups/UN.M49.Africa``.
        list: The list that defines the group.
        code: The publisher's code for the group.
        name: Name of the group.
        names: Other names of the group.
        defines: ID of the region that the group gives a definition of.
        entities: IDs of records in the packs that are the same thing as the group.
        rows: The members as the file holds them. Read ``members`` instead.
        added: The members that links in the user's own data give. For the user's own
            group, these are all of its members.
    """

    id: str
    list: PublishedList
    code: str | None
    name: str
    names: tuple[str, ...]
    defines: str | None
    entities: tuple[str, ...]
    rows: tuple[MemberRow, ...] = field(repr=False, compare=False)
    added: tuple[Member, ...] = field(default=(), repr=False, compare=False)

    @cached_property
    def members(self) -> tuple[Member, ...]:
        """Every member and period. Use ``members_on`` for one date.

        Built on first use, because most calls read few of the groups. Two threads
        that meet here build equal tuples, and either one is kept.
        """
        return (*map(_member, self.rows), *self.added)


@dataclass(frozen=True, slots=True)
class Catalogue:
    """Everything in the shipped file.

    Attributes:
        publishers: Every publisher.
        lists: Every list.
        groups: Every group, in the order of the lists.
        digest: SHA-256 of the file.
    """

    publishers: tuple[Publisher, ...]
    lists: tuple[PublishedList, ...]
    groups: tuple[GroupDefinition, ...] = field(repr=False)
    digest: str


def _read_catalogue() -> bytes:
    return (
        importlib.resources.files("resolvekit")
        .joinpath("_data/groups/groups.json")
        .read_bytes()
    )


def _date(text: str | None) -> date | None:
    return date.fromisoformat(text) if text else None


def _member(row: MemberRow) -> Member:
    """Read an undated member, stored as its ID, or a row in field order."""
    if isinstance(row, str):
        return Member(row)
    entity_id, start, end, label, code = [*row, None, None, None, None][:5]
    return Member(entity_id, _date(start), _date(end), label, code)


def _list(entry: dict[str, Any]) -> PublishedList:
    return PublishedList(
        id=entry["id"],
        publisher=entry["publisher"],
        name=entry["name"],
        names=tuple(entry.get("names", ())),
        edition=entry.get("edition"),
        published=_date(entry.get("published")),
        read=date.fromisoformat(entry["read"]),
        url=entry["url"],
        via=entry.get("via"),
        licence=entry["licence"],
        history_from=_date(entry.get("history_from")),
        partition=entry.get("partition", False),
        default=entry.get("default", False),
        fixed=entry.get("fixed", False),
        code_system=entry.get("code_system"),
    )


def _group(entry: dict[str, Any], published_list: PublishedList) -> GroupDefinition:
    return GroupDefinition(
        id=entry["id"],
        list=published_list,
        code=entry.get("code"),
        name=entry["name"],
        names=tuple(entry.get("names", ())),
        defines=entry.get("defines"),
        entities=tuple(entry.get("entities", ())),
        rows=tuple(entry["members"]),
    )


@cache
def load_catalogue() -> Catalogue:
    """Read the shipped groups once."""
    payload = _read_catalogue()
    data = json.loads(payload)
    lists = []
    groups = []
    for entry in data["lists"]:
        published_list = _list(entry)
        lists.append(published_list)
        groups.extend(_group(group, published_list) for group in entry["groups"])
    return Catalogue(
        publishers=tuple(
            Publisher(entry["name"], tuple(entry.get("aliases", ())))
            for entry in data["publishers"]
        ),
        lists=tuple(lists),
        groups=tuple(groups),
        digest=hashlib.sha256(payload).hexdigest(),
    )


def catalogue_identity() -> str:
    """Return the digest of the shipped file, and check that it is the one in use."""
    digest = hashlib.sha256(_read_catalogue()).hexdigest()
    # Reading the groups only to identify them would slow every fingerprint.
    loaded = load_catalogue.cache_info().currsize > 0
    if loaded and load_catalogue().digest != digest:
        raise ValueError("Group catalogue changed since loading")
    return digest
