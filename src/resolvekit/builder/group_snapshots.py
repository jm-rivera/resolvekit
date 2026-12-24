"""Snapshots of published country groups, and the compiler for ``groups.json``.

Each file in ``builder/data/groups/`` holds one list as its publisher issued it,
with one line per member and period. ``publishers.yaml`` beside them holds the
publishers' names. ``compile_catalogue`` checks the files against each other and
against the bundled packs, and returns the bytes of ``_data/groups/groups.json``,
which ``core/groups/`` reads.

Files are written by ``write_list``, so a refresh that finds no change leaves
every byte as it was. Remarks go in ``note``, because comments would be lost.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations
from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from resolvekit.core.util.normalization import TextNormalizer

SNAPSHOTS_DIR = Path(__file__).parent / "data" / "groups"
PUBLISHERS_FILE = "publishers.yaml"
MATCHABLE_GROUPS_PATH = Path(__file__).parent / "data" / "groups.yaml"
DATA_ROOT = Path(__file__).parents[1] / "_data"
CATALOGUE_PATH = DATA_ROOT / "groups" / "groups.json"

# The packs that group members, regions and equivalent nodes can come from.
PACK_MODULES = ("continental_unions", "continents", "countries", "regions")

_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class GroupSnapshotError(ValueError):
    """The snapshots break one or more rules.

    Attributes:
        problems: One line per broken rule.
    """

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("\n".join(self.problems))


class _Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class PublisherSnapshot(_Snapshot):
    """A publisher, and the other names a user may type for it."""

    name: str = Field(min_length=1)
    aliases: tuple[str, ...] = ()


class MemberSnapshot(_Snapshot):
    """One member of a group for one period, ``[valid_from, valid_until)``.

    A member is a country by ``iso3``, any other record in the packs by ``entity``,
    or, with neither, a line that no pack has, given by ``code`` and ``label``.

    ``label`` is the publisher's name where it differs from the canonical name, or
    could be read as another country. ``code`` is the publisher's code where the
    packs do not hold it. ``code_system`` of the list is the system it is in.
    """

    iso3: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    entity: str | None = Field(default=None, min_length=1)
    code: str | None = Field(default=None, min_length=1)
    label: str | None = Field(default=None, min_length=1)
    valid_from: date | None = Field(default=None, alias="from")
    valid_until: date | None = Field(default=None, alias="until")

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.iso3 and self.entity:
            raise ValueError("a member has iso3 or entity, and not both")
        if not self.iso3 and not self.entity and not (self.code and self.label):
            raise ValueError("a member without iso3 or entity needs code and label")
        if self.valid_from and self.valid_until and self.valid_from >= self.valid_until:
            raise ValueError("a period ends after it starts")
        return self

    @property
    def key(self) -> str:
        """What identifies the member within its group."""
        return self.iso3 or self.entity or f"code {self.code}"

    def overlaps(self, other: MemberSnapshot) -> bool:
        """Whether one date falls in both periods."""
        return (self.valid_from or date.min) < (other.valid_until or date.max) and (
            other.valid_from or date.min
        ) < (self.valid_until or date.max)


class GroupSnapshot(_Snapshot):
    """One group of a list.

    ``defines`` is the region in the packs that the group gives a definition of.
    ``entities`` are records in the packs that are the same thing as the group.
    """

    id: str = Field(min_length=1)
    code: str | None = Field(default=None, min_length=1)
    name: str = Field(min_length=1)
    names: tuple[str, ...] = ()
    defines: str | None = Field(default=None, min_length=1)
    entities: tuple[str, ...] = ()
    members: tuple[MemberSnapshot, ...]


class ListSnapshot(_Snapshot):
    """One published list: where it comes from, what it covers, and its groups.

    ``code_system`` is the name in the packs of the system that ``code`` of a member
    belongs to, such as ``oecd:dotstat``. It is unset if the packs have no such system.
    """

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    publisher: str = Field(min_length=1)
    name: str = Field(min_length=1)
    names: tuple[str, ...] = ()
    edition: str = Field(min_length=1)
    published: date | None = None
    read: date
    url: str = Field(pattern=r"^https?://\S+$")
    licence: str = Field(min_length=1)
    history_from: date | None = None
    check_after: date | None = None
    partition: bool = False
    default: bool = False
    fixed: bool = False
    code_system: str | None = Field(default=None, min_length=1)
    note: str | None = None
    groups: tuple[GroupSnapshot, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.fixed:
            return self
        if self.coverage_start is None:
            raise ValueError("a list that is not fixed needs published or history_from")
        if self.check_after is None:
            raise ValueError("a list that is not fixed needs check_after")
        return self

    @property
    def coverage_start(self) -> date | None:
        """First date the list can answer for."""
        return self.history_from or self.published


@dataclass(frozen=True, slots=True)
class PackIndex:
    """The IDs in the bundled geographic packs."""

    entity_ids: frozenset[str]
    iso3: Mapping[str, str] = field(repr=False)


# -- Files -----------------------------------------------------------------


class _Dumper(yaml.SafeDumper):
    """Writes codes such as ``011`` in quotes and never aliases a repeated value."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


class _Line(dict[str, Any]):
    """A mapping written on one line."""


class _Row(list[Any]):
    """A sequence written on one line."""


_Dumper.add_representer(
    str,
    lambda dumper, value: dumper.represent_scalar(
        "tag:yaml.org,2002:str", value, style="'" if value.isdigit() else None
    ),
)
_Dumper.add_representer(
    _Line,
    lambda dumper, value: dumper.represent_mapping(
        "tag:yaml.org,2002:map", value, flow_style=True
    ),
)
_Dumper.add_representer(
    _Row,
    lambda dumper, value: dumper.represent_sequence(
        "tag:yaml.org,2002:seq", value, flow_style=True
    ),
)


def _read_yaml(path: Path) -> Any:
    # The loader is a safe one, chosen for speed.
    return yaml.load(path.read_bytes(), Loader=_Loader)


def _dump(data: Any) -> str:
    return yaml.dump(
        data,
        Dumper=_Dumper,
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
        width=float("inf"),
    )


def load_publishers(directory: Path = SNAPSHOTS_DIR) -> tuple[PublisherSnapshot, ...]:
    """Read ``publishers.yaml``."""
    return tuple(
        PublisherSnapshot.model_validate(entry)
        for entry in _read_yaml(directory / PUBLISHERS_FILE)
    )


def load_list(path: Path) -> ListSnapshot:
    """Read one list, which must be in the file named after its ID."""
    snapshot = ListSnapshot.model_validate(_read_yaml(path))
    if path.stem != snapshot.id:
        raise GroupSnapshotError([f"{path.name}: holds the list {snapshot.id!r}"])
    return snapshot


def load_lists(directory: Path = SNAPSHOTS_DIR) -> tuple[ListSnapshot, ...]:
    """Read every list, in the order of their IDs."""
    paths = [path for path in directory.glob("*.yaml") if path.name != PUBLISHERS_FILE]
    return tuple(load_list(path) for path in sorted(paths, key=lambda path: path.stem))


def _member_order(member: MemberSnapshot) -> tuple[int, str, date]:
    """Countries first, then other records, then lines that no pack has."""
    kind = 0 if member.iso3 else 1 if member.entity else 2
    return kind, member.key, member.valid_from or date.min


def dump_list(snapshot: ListSnapshot) -> str:
    """Return the text of a list's file. Members are sorted; groups keep their order."""
    data = snapshot.model_dump(by_alias=True, exclude_defaults=True, exclude={"groups"})
    if snapshot.names:
        data["names"] = _Row(snapshot.names)
    data["groups"] = []
    for group in snapshot.groups:
        entry = group.model_dump(exclude_defaults=True, exclude={"members"})
        for key in ("names", "entities"):
            if key in entry:
                entry[key] = _Row(entry[key])
        entry["members"] = [
            _Line(member.model_dump(by_alias=True, exclude_defaults=True))
            for member in sorted(group.members, key=_member_order)
        ]
        data["groups"].append(entry)
    return _dump(data)


def write_list(snapshot: ListSnapshot, directory: Path = SNAPSHOTS_DIR) -> Path:
    """Write a list to the file named after its ID, and return the path."""
    path = directory / f"{snapshot.id}.yaml"
    path.write_text(dump_list(snapshot), encoding="utf-8", newline="\n")
    return path


def read_pack_index(data_root: Path = DATA_ROOT) -> PackIndex:
    """Read the entity IDs and ISO3 codes of the bundled geographic packs."""
    entity_ids: set[str] = set()
    iso3: dict[str, str] = {}
    for module in PACK_MODULES:
        path = data_root / "geo" / module / "entities.sqlite"
        uri = f"{path.resolve().as_uri()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            entity_ids.update(
                eid for (eid,) in conn.execute("SELECT entity_id FROM entities")
            )
            iso3.update(
                conn.execute("SELECT value, entity_id FROM codes WHERE system = 'iso3'")
            )
    return PackIndex(entity_ids=frozenset(entity_ids), iso3=iso3)


def read_matchable_names(
    path: Path = MATCHABLE_GROUPS_PATH,
) -> dict[str, tuple[str, ...]]:
    """Return the names under which ``resolve()`` finds each group, by group ID."""
    return {
        group["id"]: (group["canonical_name"], *map(str, group.get("aliases", ())))
        for group in _read_yaml(path)["groups"]
    }


# -- Rules -----------------------------------------------------------------


def _member_problems(
    snapshot: ListSnapshot, group: GroupSnapshot, packs: PackIndex
) -> Iterator[str]:
    where = f"{snapshot.id}: {group.id}"
    if not group.members:
        yield f"{where}: has no members"
    periods: defaultdict[str, list[MemberSnapshot]] = defaultdict(list)
    for member in group.members:
        periods[member.key].append(member)
        if member.iso3 and member.iso3 not in packs.iso3:
            yield f"{where}: unknown iso3 {member.iso3!r}"
        if member.entity and member.entity not in packs.entity_ids:
            yield f"{where}: unknown entity {member.entity!r}"
    for key, lines in periods.items():
        if any(first.overlaps(second) for first, second in combinations(lines, 2)):
            yield f"{where}: {key} has periods that overlap"


def _partition_problems(snapshot: ListSnapshot) -> Iterator[str]:
    lines: defaultdict[str, list[tuple[str, MemberSnapshot]]] = defaultdict(list)
    for group in snapshot.groups:
        for member in group.members:
            lines[member.key].append((group.id, member))
    for key, held in lines.items():
        for (first_id, first), (second_id, second) in combinations(held, 2):
            if first_id != second_id and first.overlaps(second):
                yield (
                    f"{snapshot.id}: {key} is in {first_id} and {second_id} "
                    "on one date, in a list marked partition"
                )


def _id_problems(lists: Sequence[ListSnapshot], packs: PackIndex) -> Iterator[str]:
    owners: dict[str, str] = {}
    for snapshot in lists:
        prefix = f"groups/{snapshot.id}"
        for group in snapshot.groups:
            where = f"{snapshot.id}: {group.id}"
            if (
                group.id not in packs.entity_ids
                and group.id != prefix
                and not group.id.startswith(f"{prefix}.")
            ):
                yield f"{where}: a new group's ID starts with {prefix!r}"
            for entity_id in (group.id, *group.entities):
                if entity_id in owners:
                    yield f"{where}: {entity_id!r} already belongs to {owners[entity_id]}"
                owners.setdefault(entity_id, group.id)
            for entity_id in (*group.entities, *filter(None, [group.defines])):
                if entity_id not in packs.entity_ids:
                    yield f"{where}: unknown entity {entity_id!r}"


def _name_problems(
    publishers: Sequence[PublisherSnapshot],
    lists: Sequence[ListSnapshot],
    names: Mapping[str, tuple[str, ...]],
) -> Iterator[str]:
    normalize = TextNormalizer().normalize
    known: dict[str, str] = {}
    for publisher in publishers:
        for name in {normalize(name) for name in (publisher.name, *publisher.aliases)}:
            if name in known:
                yield f"publisher name {name!r} is used by {known[name]} and {publisher.name}"
            known.setdefault(name, publisher.name)

    publisher_names = {publisher.name for publisher in publishers}
    defaults: dict[str, str] = {}
    by_publisher: dict[tuple[str, str], str] = {}
    labels: dict[tuple[str, str], str] = {}
    for snapshot in lists:
        if snapshot.publisher not in publisher_names:
            yield f"{snapshot.id}: unknown publisher {snapshot.publisher!r}"
        in_list: dict[str, str] = {}
        for group in snapshot.groups:
            for name in {normalize(name) for name in names[group.id]}:
                if name in in_list:
                    yield (
                        f"{snapshot.id}: {in_list[name]} and {group.id} "
                        f"share the name {name!r}"
                    )
                in_list[name] = group.id
            for member in group.members:
                if member.label is None:
                    continue
                label = (snapshot.publisher, normalize(member.label))
                if labels.setdefault(label, member.key) != member.key:
                    yield (
                        f"{snapshot.id}: {group.id}: the label {member.label!r} means "
                        f"{labels[label]} and {member.key}"
                    )
        if not snapshot.default:
            for name, group_id in in_list.items():
                owner = by_publisher.setdefault((snapshot.publisher, name), group_id)
                if owner != group_id:
                    yield (
                        f"{snapshot.id}: {group_id} shares the name {name!r} with "
                        f"{owner}, of the same publisher, and neither list is default"
                    )
        else:
            for name, group_id in in_list.items():
                if name in defaults:
                    yield (
                        f"{snapshot.id}: {group_id} shares the name {name!r} with "
                        f"{defaults[name]}, and both lists are marked default"
                    )
                defaults.setdefault(name, group_id)


# -- Compiler --------------------------------------------------------------


def _group_names(
    lists: Sequence[ListSnapshot], matchable: Mapping[str, tuple[str, ...]]
) -> dict[str, tuple[str, ...]]:
    """Collect each group's names, its own first, one spelling per normalized form."""
    normalize = TextNormalizer().normalize
    collected = {}
    for snapshot in lists:
        for group in snapshot.groups:
            names = {normalize(group.name): group.name}
            for name in group.names:
                names.setdefault(normalize(name), name)
            for entity_id in (group.id, *group.entities):
                for name in matchable.get(entity_id, ()):
                    names.setdefault(normalize(name), name)
            collected[group.id] = tuple(names.values())
    return collected


def _present(**values: Any) -> dict[str, Any]:
    """Leave out what is unset, and write dates as text."""
    return {
        key: value.isoformat() if isinstance(value, date) else value
        for key, value in values.items()
        if value not in (None, False, ())
    }


def _compile_member(member: MemberSnapshot, packs: PackIndex) -> str | list[str | None]:
    """Write an undated member as its ID, and others as a list without trailing nulls."""
    row = [
        packs.iso3[member.iso3] if member.iso3 else member.entity,
        member.valid_from.isoformat() if member.valid_from else None,
        member.valid_until.isoformat() if member.valid_until else None,
        member.label,
        member.code,
    ]
    while row[-1] is None:
        row.pop()
    return row[0] if len(row) == 1 and row[0] else row


def compile_lists(
    publishers: Sequence[PublisherSnapshot],
    lists: Sequence[ListSnapshot],
    *,
    packs: PackIndex,
    matchable_names: Mapping[str, tuple[str, ...]],
) -> bytes:
    """Check the snapshots and return the bytes of the catalogue.

    Equal snapshots give equal bytes.

    Args:
        publishers: Every publisher that a list names.
        lists: The lists, in the order to write them.
        packs: IDs that members and regions may refer to.
        matchable_names: Names that ``resolve()`` knows for a group, by group ID.
            They also find the group in the catalogue.

    Raises:
        GroupSnapshotError: If a rule is broken. It holds every problem found.
    """
    names = _group_names(lists, matchable_names)
    problems = [
        *_id_problems(lists, packs),
        *_name_problems(publishers, lists, names),
    ]
    for snapshot in lists:
        for group in snapshot.groups:
            problems.extend(_member_problems(snapshot, group, packs))
        if snapshot.partition:
            problems.extend(_partition_problems(snapshot))
    if problems:
        raise GroupSnapshotError(problems)

    catalogue = {
        "version": 1,
        "publishers": [
            _present(name=publisher.name, aliases=publisher.aliases)
            for publisher in publishers
        ],
        "lists": [
            _present(
                id=snapshot.id,
                publisher=snapshot.publisher,
                name=snapshot.name,
                names=snapshot.names,
                edition=snapshot.edition,
                published=snapshot.published,
                read=snapshot.read,
                url=snapshot.url,
                licence=snapshot.licence,
                history_from=snapshot.coverage_start,
                partition=snapshot.partition,
                default=snapshot.default,
                fixed=snapshot.fixed,
                code_system=snapshot.code_system,
                groups=[
                    _present(
                        id=group.id,
                        code=group.code,
                        name=group.name,
                        names=names[group.id][1:],
                        defines=group.defines,
                        entities=group.entities,
                        members=[
                            _compile_member(member, packs)
                            for member in sorted(group.members, key=_member_order)
                        ],
                    )
                    for group in snapshot.groups
                ],
            )
            for snapshot in lists
        ],
    }
    text = json.dumps(catalogue, ensure_ascii=False, separators=(",", ":"))
    return f"{text}\n".encode()


def compile_catalogue(directory: Path = SNAPSHOTS_DIR) -> bytes:
    """Compile the snapshots in *directory* against the bundled packs."""
    return compile_lists(
        load_publishers(directory),
        load_lists(directory),
        packs=read_pack_index(),
        matchable_names=read_matchable_names(),
    )


def catalogue_is_current(path: Path = CATALOGUE_PATH) -> bool:
    """Whether the shipped file equals what the snapshots compile to."""
    return path.is_file() and path.read_bytes() == compile_catalogue()


def overdue_lists(
    lists: Sequence[ListSnapshot], *, today: date
) -> tuple[ListSnapshot, ...]:
    """Return the lists whose ``check_after`` date has come."""
    return tuple(
        snapshot
        for snapshot in lists
        if snapshot.check_after is not None and snapshot.check_after <= today
    )
