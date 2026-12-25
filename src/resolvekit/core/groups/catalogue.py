"""The group catalogue: its records, and the reader of the shipped file.

The first use of a group waits for these classes. Python builds a named tuple ten
times faster than a frozen dataclass. ``Member`` has slots, which are faster to read,
because a call can read thousands of members.
"""

import hashlib
import importlib.resources
import json
from collections.abc import Mapping
from datetime import date
from functools import cache
from typing import Any, Literal, NamedTuple, override

# Joins the fields of a member in the file. The compiler refuses it in a label.
FIELD_SEPARATOR = "|"

# What the terms of a source allow. "open" is any use, with credit at most.
# "restricted" asks for permission for some use. "unstated" gives no terms.
type Reuse = Literal["open", "restricted", "unstated"]


class Publisher(NamedTuple):
    """Who publishes a list, and the other names a user may type for it."""

    name: str
    aliases: tuple[str, ...]


class PublishedList(NamedTuple):
    """One published list of groups, in one edition.

    Attributes:
        id: Stable ID, such as ``WB.IncomeGroup``.
        publisher: Name of the publisher. For the user's own data, the module or pack.
        name: Name of the list. Empty for the user's own data.
        names: Other names of the list.
        edition: The publisher's edition. None if the publisher states none.
        published: Date the edition came into force, if the publisher states one.
        read: Date on which the source was read. None, like the address, the licence
            and the reuse, for the user's own data.
        url: Address of the source.
        via: The organization whose copy of the list was read, if it was not the
            publisher's own.
        licence: Licence of the source.
        reuse: What the terms of the source allow. It is set by hand in the list
            file, and does not follow from the text of ``licence``.
        history_from: First date the list can answer for. None if it answers for
            every date.
        partition: Each member is in one group at most on any date.
        default: The list answers for a name that several lists have.
        fixed: The groups never change, so dates do not apply.
        single_edition: No member has joined or left since ``history_from``, so the
            list holds its current edition only.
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
    reuse: Reuse | None = None
    history_from: date | None = None
    partition: bool = False
    default: bool = False
    fixed: bool = False
    single_edition: bool = False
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


class Member:
    """One member of a group for the period ``[valid_from, valid_until)``.

    Several groups can share one, so it must not change.

    Attributes:
        entity_id: ID in the packs. None for a line that no pack has.
        valid_from: First day of membership. None if it began before the list.
        valid_until: First day after membership. None if it has not ended.
        label: The publisher's name, where it differs from the canonical name.
        code: The publisher's code, where the packs do not hold it.
    """

    __slots__ = ("code", "entity_id", "label", "valid_from", "valid_until")

    def __init__(
        self,
        entity_id: str | None,
        valid_from: date | None = None,
        valid_until: date | None = None,
        label: str | None = None,
        code: str | None = None,
    ) -> None:
        self.entity_id = entity_id
        self.valid_from = valid_from
        self.valid_until = valid_until
        self.label = label
        self.code = code

    def _fields(self) -> tuple[str | date | None, ...]:
        dates = (self.valid_from, self.valid_until)
        return self.entity_id, *dates, self.label, self.code

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Member):
            return NotImplemented
        return self._fields() == other._fields()

    @override
    def __hash__(self) -> int:
        return hash(self._fields())

    @override
    def __repr__(self) -> str:
        return f"Member{self._fields()}"

    @property
    def key(self) -> str:
        """The entity ID, or the publisher's code for a line that no pack has."""
        return self.entity_id or self.code or ""

    def holds_on(self, day: date) -> bool:
        """Whether *day* falls in the period of membership."""
        return (self.valid_from is None or self.valid_from <= day) and (
            self.valid_until is None or day < self.valid_until
        )


class MemberTable:
    """The members of the shipped groups, built on first use.

    Groups share a member with the same period. The file holds each one once, and a
    group holds its positions as text. Two threads that meet here build equal members.
    """

    __slots__ = ("_groups", "_members")

    def __init__(self, members: list[str]) -> None:
        self._members: list[str | Member] = [*members]
        self._groups: dict[str, tuple[Member, ...]] = {}

    def read(self, positions: str) -> tuple[Member, ...]:
        """Return the members at these positions."""
        known = self._groups.get(positions)
        if known is not None:
            return known
        members = []
        for position in map(int, positions.split()):
            member = self._members[position]
            if isinstance(member, str):
                member = self._members[position] = _member(member)
            members.append(member)
        found = self._groups[positions] = tuple(members)
        return found


class GroupDefinition(NamedTuple):
    """One group of a published list.

    Attributes:
        id: Stable ID, such as ``groups/UN.M49.Africa``.
        list: The list that defines the group.
        code: The publisher's code for the group.
        name: Name of the group.
        names: Other names of the group.
        defines: ID of the region that the group gives a definition of.
        entities: IDs of records in the packs that are the same thing as the group.
        shared_names: Names that find the group too, and that other lists use for
            other countries. The list is not the default for them.
        added: The members that links in the user's own data give. For the user's own
            group, these are all of its members.
        table: The members of the shipped groups. None for the user's own group.
        positions: The places of the group's members in ``table``.
    """

    id: str
    list: PublishedList
    code: str | None
    name: str
    names: tuple[str, ...]
    defines: str | None
    entities: tuple[str, ...]
    shared_names: tuple[str, ...] = ()
    added: tuple[Member, ...] = ()
    table: MemberTable | None = None
    positions: str = ""

    @property
    def all_names(self) -> tuple[str, ...]:
        """Every name that finds the group, its own first."""
        return (self.name, *self.names, *self.shared_names)

    @property
    def members(self) -> tuple[Member, ...]:
        """Every member and period. Use ``members_on`` for one date."""
        if self.table is None:
            return self.added
        return self.table.read(self.positions) + self.added


class Catalogue(NamedTuple):
    """Everything in the shipped file.

    Attributes:
        publishers: Every publisher.
        lists: Every list.
        groups: Every group, in the order of the lists.
        names: The positions of the groups that each name finds, by the key that
            ``core.groups.lookup.name_key`` gives.
        digest: SHA-256 of the file.
    """

    publishers: tuple[Publisher, ...]
    lists: tuple[PublishedList, ...]
    groups: tuple[GroupDefinition, ...]
    names: Mapping[str, str]
    digest: str


def _read_catalogue() -> bytes:
    return (
        importlib.resources.files("resolvekit")
        .joinpath("_data/groups/groups.json")
        .read_bytes()
    )


def _date(text: str | None) -> date | None:
    return date.fromisoformat(text) if text else None


def _member(text: str) -> Member:
    fields = text.split(FIELD_SEPARATOR)
    entity_id, start, end, label, code = [*fields, "", "", "", ""][:5]
    return Member(
        entity_id or None, _date(start), _date(end), label or None, code or None
    )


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
        reuse=entry["reuse"],
        history_from=_date(entry.get("history_from")),
        partition=entry.get("partition", False),
        default=entry.get("default", False),
        fixed=entry.get("fixed", False),
        single_edition=entry.get("single_edition", False),
        code_system=entry.get("code_system"),
    )


def _group(
    entry: dict[str, Any], published_list: PublishedList, table: MemberTable
) -> GroupDefinition:
    return GroupDefinition(
        id=entry["id"],
        list=published_list,
        code=entry.get("code"),
        name=entry["name"],
        names=tuple(entry.get("names", ())),
        defines=entry.get("defines"),
        entities=tuple(entry.get("entities", ())),
        shared_names=tuple(entry.get("shared_names", ())),
        table=table,
        positions=entry["members"],
    )


@cache
def load_catalogue() -> Catalogue:
    """Read the shipped groups once."""
    payload = _read_catalogue()
    data = json.loads(payload)
    table = MemberTable(data["members"])
    lists = []
    groups = []
    for entry in data["lists"]:
        published_list = _list(entry)
        lists.append(published_list)
        groups.extend(_group(group, published_list, table) for group in entry["groups"])
    return Catalogue(
        publishers=tuple(
            Publisher(entry["name"], tuple(entry.get("aliases", ())))
            for entry in data["publishers"]
        ),
        lists=tuple(lists),
        groups=tuple(groups),
        names=data["names"],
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
