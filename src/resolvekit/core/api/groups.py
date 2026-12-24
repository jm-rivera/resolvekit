"""``group()`` and ``groups()``: country groups as their publishers define them.

The shipped groups come from ``core/groups/``. The ``member_of`` links in the user's
own data make groups too, or add members to a shipped one.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from functools import cached_property
from typing import TYPE_CHECKING, Any, NamedTuple, overload, override

from resolvekit.core.api._pivot import validate_scalar_pivot
from resolvekit.core.api.bulk.native import _is_per_row_value
from resolvekit.core.api.entities.containment import (
    ContainmentStart,
    StartNode,
    output_values,
)
from resolvekit.core.api.entities.lookup import name_owners
from resolvekit.core.api.entities.ownership import (
    ambiguous_owners_error,
    entity_owners,
)
from resolvekit.core.api.group_values import (
    Column,
    listed,
    read_column,
    read_date,
    read_dates,
    report_unread,
)
from resolvekit.core.api.loading.store_builder import is_shipped
from resolvekit.core.api.query.match_policy import warn_caller
from resolvekit.core.api.query.operation import Operation
from resolvekit.core.errors import (
    AmbiguousResolutionError,
    EntityNotFoundError,
    GroupCoverageError,
    OutputMissingError,
    ResolutionError,
    ResolverError,
    _resolution_error,
)
from resolvekit.core.groups import (
    GroupDefinition,
    GroupIndex,
    Member,
    PublishedList,
    Publisher,
    load_catalogue,
    members_on,
    shipped_groups,
)
from resolvekit.core.linking.containment import COUNTRY_TYPE
from resolvekit.core.model import ResolutionStatus
from resolvekit.core.model._repr import escape, scoped_table

if TYPE_CHECKING:
    from collections.abc import Mapping

    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.model import EntityRecord, RelationRecord

_RELATION = "member_of"
# A longer list of groups prints one line for each published list.
_TABLE_ROWS = 60
# Width at which a cell of the printed table is cut. The last column is never cut
# in a table of groups, because it is code to copy.
_CELL_WIDTH = 36
_NAMES_WIDTH = 60


class Membership(NamedTuple):
    """One period in which a group had a member, from ``Group.history()``.

    Periods sort by first date, then member. One without a first date comes first.

    Attributes:
        member: The member, as ``Group.members()`` returns it.
        valid_from: First day of membership. None if the source does not say.
        valid_until: First day after membership. None for a current member.
    """

    member: str
    valid_from: date | None
    valid_until: date | None

    # A tuple compares None with a date, which fails.
    @override
    def __lt__(self, other: tuple[Any, ...]) -> bool:
        return _period_order(self) < _period_order(other)

    @override
    def __le__(self, other: tuple[Any, ...]) -> bool:
        return _period_order(self) <= _period_order(other)

    @override
    def __gt__(self, other: tuple[Any, ...]) -> bool:
        return _period_order(self) > _period_order(other)

    @override
    def __ge__(self, other: tuple[Any, ...]) -> bool:
        return _period_order(self) >= _period_order(other)


def _period_order(period: tuple[Any, ...]) -> tuple[date, str, date]:
    member, valid_from, valid_until = period
    return valid_from or date.min, member, valid_until or date.max


@dataclass(frozen=True, slots=True, repr=False)
class Group:
    """One publisher's definition of a group, with its members on one date.

    Get one with ``group()`` or ``groups()``. The members do not change after that.

    Attributes:
        id: Stable ID, such as ``"groups/UN.M49.Africa"``. ``group()`` accepts it.
        name: Name of the group.
        publisher: Who defines the group, such as ``"World Bank"``. For a group in
            your own data, its module or domain.
        list_name: The published list, such as ``"Income groups"``. None for a group
            in your own data, like ``edition``, ``url`` and ``licence``.
        edition: The edition of the list. None if the publisher states none.
        code: The publisher's code for the group, if it has one.
        as_of: The date asked for. None means the day on which the group was opened,
            or a group whose members never change.
        url: Address of the source.
        licence: Licence of the source.
    """

    id: str
    name: str
    publisher: str
    list_name: str | None
    edition: str | None
    code: str | None
    as_of: date | None
    url: str | None
    licence: str | None
    # None when the resolver holds no countries, so nothing tells them apart.
    _countries: tuple[Member, ...] | None
    _lines: tuple[Member, ...]
    _definition: GroupDefinition = field(compare=False)
    _index: GroupIndex = field(compare=False)
    _resolver: Callable[[], Resolver] = field(compare=False)

    @property
    def citation(self) -> str:
        """The group, its source and its size in one sentence for a footnote."""
        published = self._definition.list
        source = published.label
        if published.via:
            source += f", as given by {published.via}"
        if self.edition:
            source += f", edition {self.edition}"
        dated = f" on {self.as_of}" if self.as_of else ""
        text = f"{self.name} ({source}): {self._size}{dated}."
        if self.url:
            text += f" {self.url}"
            text += f" (read {published.read})." if published.read else "."
        return text

    def countries(self, *, to: str | None = None) -> list[str]:
        """Return the members that are countries or territories, sorted by ID.

        Args:
            to: Code system or name to return, such as ``"iso3"`` or ``"name"``. None
                returns entity IDs. A country without the code is left out, with a
                warning.

        Raises:
            UnknownCodeSystemError: If no loaded pack has the code system.
            ResolverError: If the resolver holds no countries.
        """
        if self._countries is None:
            raise ResolverError(
                f"cannot tell which members of {self.name!r} are countries",
                hint="no loaded module has countries; add 'geo.countries'",
            )
        if to is None:
            return [member.key for member in self._countries]
        values, missing = self._read(self._countries, to)
        if missing:
            warn_caller(
                f"{self._without(missing, to, 'countries', count=len(self._countries))}. "
                f"{'It is' if len(missing) == 1 else 'They are'} left out."
            )
        return values

    def members(self, *, to: str | None = None) -> list[str]:
        """Return every member: the countries, then the lines that are no country.

        Some publishers add up lines that belong to no country, such as "Africa
        unspecified" in the aid statistics of the OECD.

        Args:
            to: Code system or name to return, such as ``"iso3"`` or ``"name"``. None
                returns entity IDs, and the publisher's code for a line that has none.

        Raises:
            OutputMissingError: If a member does not have the code.
            UnknownCodeSystemError: If no loaded pack has the code system.
        """
        return self._outputs(
            (*(self._countries or ()), *self._lines),
            to,
            hint=f'countries(to="{to}") leaves out what has no code',
        )

    def history(self, *, to: str | None = None) -> list[Membership]:
        """Return every period of membership that the list records.

        The date of the group does not matter. A member that left and came back has
        one row for each period. ``pd.DataFrame(group.history())`` gives a table with
        the columns ``member``, ``valid_from`` and ``valid_until``.

        Args:
            to: Code system or name of the members, as in ``members()``.

        Returns:
            The periods by first date, then member. Those without one come first.

        Raises:
            OutputMissingError: If a member does not have the code.
            UnknownCodeSystemError: If no loaded pack has the code system.
        """
        periods = self._definition.members
        members = {member.key: member for member in periods}
        values = self._outputs(
            tuple(members.values()),
            to,
            hint='history(to="name") or history() works for a member without a code',
        )
        names = dict(zip(members, values, strict=True))
        # Your own data can repeat a period that the published list has.
        return sorted(
            {
                Membership(names[one.key], one.valid_from, one.valid_until)
                for one in periods
            }
        )

    @overload
    def contains(
        self, values: str | float | None, *, from_system: str | None = None
    ) -> bool: ...
    @overload
    def contains(
        self, values: list[Any], *, from_system: str | None = None
    ) -> list[bool]: ...
    @overload
    def contains(self, values: Any, *, from_system: str | None = None) -> Any: ...
    def contains(self, values: Any, *, from_system: str | None = None) -> Any:
        """Tell which values are members of the group.

        ``df[group("EU").contains(df["country"])]`` keeps the rows of EU countries.

        A value can be a name, a code or an entity ID. The publisher's own names come
        first, so "Congo" is the Republic of the Congo for the OECD. Other names are
        read as ``bulk()`` reads them.

        One ``UserWarning`` counts the rows that are False because the value was not
        recognized, could mean several places, or is a line for no single country,
        such as "Africa unspecified".

        Args:
            values: One value, or a column of them in any shape that ``bulk()`` takes.
            from_system: Code system of the values, such as ``"iso3"`` or ``"iso_numeric"``.
                Needed for codes that are numbers.

        Returns:
            True or False for one value. For a column, the same shape, with the index
            and name kept. A missing value is False.

        Raises:
            ValueError: If a value is a number and ``from_system`` is not given.
            UnknownCodeSystemError: If no loaded pack has the code system.
            RuntimeError: If the resolver has been closed.
        """
        column = Column.of(values)
        members = {member.key for member in (*(self._countries or ()), *self._lines)}
        with Operation(resolver := self._resolver()):
            reading = read_column(
                column,
                resolver=resolver,
                index=self._index,
                published=self._definition.list,
                members=members,
                from_system=from_system,
                call='contains(values, from_system="{}")',
            )
            notes = report_unread(
                column,
                reading,
                resolver=resolver,
                index=self._index,
                members=members,
                group=self._definition,
                as_of=self.as_of,
            )
        if notes:
            _warn_rows(f"{self.name} ({self._source}) counts these as False", notes)
        inside = {text for text, key in reading.keys.items() if key in members}
        return column.restore([text in inside for text in column.texts], bool)

    def __repr__(self) -> str:
        edition = self._definition.list.edition_label
        parts = [self.name, ", ".join(filter(None, (self._source, edition)))]
        if self.as_of:
            parts.append(f"on {self.as_of}")
        parts.append(self._size)
        others = len(self._index.named(self.name)) - 1
        if others > 0:
            noun = "definition" if others == 1 else "definitions"
            parts.append(f'{others} other {noun}, see groups("{self.name}")')
        return f"<Group {' | '.join(parts)}>"

    def _bound(self, resolver: Callable[[], Resolver]) -> Group:
        """Return the group with another way to get the resolver that ``to`` reads."""
        return replace(self, _resolver=resolver)

    @property
    def _source(self) -> str:
        return self._definition.list.label

    @property
    def _size(self) -> str:
        lines = len(self._lines)
        if not self._countries:
            return f"{lines} {'member' if lines == 1 else 'members'}"
        count = len(self._countries)
        noun = "country or territory" if count == 1 else "countries and territories"
        text = f"{count} {noun}"
        if lines:
            text += f", {lines} other {'line' if lines == 1 else 'lines'}"
        return text

    def _outputs(
        self, members: tuple[Member, ...], to: str | None, *, hint: str
    ) -> list[str]:
        """Return the key or the value of each member. Each one must have a value."""
        if to is None:
            return [member.key for member in members]
        values, missing = self._read(members, to)
        if missing:
            raise OutputMissingError(
                entity_id=missing[0].key,
                requested=to,
                available_codes=[],
                message=self._without(missing, to, "members", count=len(members)),
                hint=hint,
            )
        return values

    def _read(
        self, members: tuple[Member, ...], to: str
    ) -> tuple[list[str], list[Member]]:
        """Return the values of the members, and the members that have none."""
        resolver = self._resolver()
        with Operation(resolver):
            runner = resolver._runner
            validate_scalar_pivot(
                to, available_code_systems=runner.available_code_systems
            )
            ids = {member.entity_id for member in members if member.entity_id}
            held = sorted(runner.entity_types_by_id(ids))
            found: Mapping[str, str | None]
            if to in runner.available_code_systems:
                found = runner.codes_by_id(set(held), to)
            else:
                values_held = output_values(held, to, runner=runner)
                found = dict(zip(held, values_held, strict=True))
        values: list[str] = []
        missing: list[Member] = []
        for member in members:
            value = found.get(member.key)
            if value is None and to == "name":
                value = member.label
            if value is None and to == self._definition.list.code_system:
                value = member.code
            if value is None:
                missing.append(member)
            else:
                values.append(value)
        return values, missing

    def _without(self, missing: list[Member], to: str, noun: str, *, count: int) -> str:
        """Say how many members have no such code, and name the first ones."""
        with Operation(resolver := self._resolver()):
            names = resolver._runner.canonical_names_by_id(
                {member.key for member in missing if member.label is None}
            )
        names_shown = listed(
            [member.label or names.get(member.key, member.key) for member in missing]
        )
        verb = "has" if len(missing) == 1 else "have"
        return (
            f"{len(missing)} of the {count} {noun} of {self.name} "
            f"({self._source}) {verb} no {to!r} code: {names_shown}"
        )


def _warn_rows(title: str, notes: list[str]) -> None:
    warn_caller("\n  ".join((f"{title}:", *notes)))


class GroupList(Sequence[Group]):
    """Groups that print as a table.

    A long list prints one line for each published list. The groups are still all
    there to loop over or to index.
    """

    __slots__ = ("_groups",)

    def __init__(self, groups: Iterable[Group]) -> None:
        self._groups = tuple(groups)

    def __len__(self) -> int:
        return len(self._groups)

    @overload
    def __getitem__(self, index: int) -> Group: ...
    @overload
    def __getitem__(self, index: slice) -> GroupList: ...
    @override
    def __getitem__(self, index: int | slice) -> Group | GroupList:
        if isinstance(index, slice):
            return GroupList(self._groups[index])
        return self._groups[index]

    def __repr__(self) -> str:
        title, rows = self._table()
        if not rows:
            return title
        cells = [[*(_shorten(cell) for cell in row[:-1]), row[-1]] for row in rows]
        widths = [max(map(len, column)) for column in zip(*cells, strict=True)]
        lines = (
            "  ".join(
                cell.ljust(width) for cell, width in zip(row, widths, strict=True)
            ).rstrip()
            for row in cells
        )
        return "\n".join((title, "", *lines))

    def _repr_html_(self) -> str:
        """Render the same table for a notebook."""
        title, rows = self._table()
        body = "\n".join(
            "<tr>" + "".join(f"<{tag}>{escape(cell)}</{tag}>" for cell in row) + "</tr>"
            for tag, row in zip(("th", *["td"] * len(rows)), rows, strict=False)
        )
        return scoped_table(
            prefix="rk-groups",
            rows_html=f"<caption>{escape(title)}</caption>\n{body}",
            css_class="rk-groups",
        )

    def _bound(self, resolver: Callable[[], Resolver]) -> GroupList:
        return GroupList(group._bound(resolver) for group in self._groups)

    def _table(self) -> tuple[str, list[list[str]]]:
        """Return a title, and the rows of the table with the heading first."""
        if not self._groups:
            return "No groups", []
        if len(self._groups) > _TABLE_ROWS:
            return self._overview()
        lines = any(group._countries and group._lines for group in self._groups)
        rows = [["Name", "Source", "Edition", "Countries", "Other lines", "Open with"]]
        for group in self._groups:
            countries = len(group._countries or ())
            rows.append(
                [
                    group.name,
                    group._source,
                    group._definition.list.edition_label,
                    str(countries or ""),
                    str(len(group._lines) or ""),
                    group._index.call(group._definition, as_of=group.as_of),
                ]
            )
        if not lines and all(group._countries for group in self._groups):
            for row in rows:
                del row[4]
        count = len(self._groups)
        return f"{count} {'group' if count == 1 else 'groups'}", rows

    def _overview(self) -> tuple[str, list[list[str]]]:
        by_list: defaultdict[tuple[str, str], list[str]] = defaultdict(list)
        for group in self._groups:
            edition = group._definition.list.edition_label
            by_list[group._source, edition].append(group.name)
        rows = [["Source", "Edition", "Groups", "Names"]]
        rows += [
            [source, edition, str(len(names)), _shorten(", ".join(names), _NAMES_WIDTH)]
            for (source, edition), names in by_list.items()
        ]
        source = self._groups[0]._source
        return (
            f"{len(self._groups)} groups in {len(by_list)} lists\n"
            f'See one list with groups(source="{source}"), one name with '
            f'groups("{self._groups[0].name}"),\n'
            'and the groups of a country with groups(member="Kenya").'
        ), rows


def _shorten(text: str, width: int = _CELL_WIDTH) -> str:
    return text if len(text) <= width else f"{text[: width - 1]}…"


class GroupFinder:
    """Finds the groups that a resolver knows. A resolver keeps one while open."""

    def __init__(self, resolver: Resolver) -> None:
        self._resolver = resolver
        self._runner = resolver._runner

    def group(self, name: str, *, source: str | None, as_of: date | None) -> Group:
        """Return one group. See ``Resolver.group``."""
        definition = self._index.get(self._known_name(name), source=source)
        if as_of is not None and definition.list.fixed:
            warn_caller(
                f"as_of is ignored for {definition.name!r}: its members are frozen"
            )
        return self._open([definition], as_of)[0]

    def check_coverage(self, entity_ids: Iterable[str], as_of: date) -> None:
        """Raise ``GroupCoverageError`` for a shipped group that has no such date."""
        for entity_id in entity_ids:
            for definition in shipped_groups().for_entity(entity_id):
                members_on(definition, as_of)

    def containment_start(
        self, container: str | EntityRecord | Group, as_of: date | None
    ) -> ContainmentStart:
        """Return where ``Resolver.within`` starts: at a place, or at a group's members.

        A group is a container by its own ID or by a record that stands for it. The
        region that a group only gives a definition of stays a place.
        """
        nodes: dict[str, StartNode] = {}
        if isinstance(container, Group):
            definition = container._definition
            as_of = as_of or container.as_of
        else:
            try:
                record = self._resolver._resolve_container(container)
            except EntityNotFoundError:
                # Most groups have no record in the packs.
                definition = self._shipped(str(container))
                if definition is None:
                    raise
            else:
                definition = self._shipped(record.entity_id)
                # Links to an ID that one pack holds can only mean its entity.
                owners, _ = entity_owners(record.entity_id, runner=self._runner)
                pack_id = (
                    next((pack for pack, held in owners if held == record), None)
                    if len(owners) > 1
                    else None
                )
                nodes[record.entity_id] = StartNode(
                    record.entity_id, record.entity_type, pack_id
                )
        if definition is None:
            return ContainmentStart(list(nodes.values()), [], as_of)
        # The list of a group in the user's own data has the ID of its pack.
        published = definition.list
        pack_id = None if published.shipped else published.id
        for entity_id in (definition.id, *definition.entities):
            nodes.setdefault(entity_id, StartNode(entity_id, None, pack_id))
        members = [
            member.entity_id
            for member in members_on(definition, as_of)
            if member.entity_id is not None
        ]
        return ContainmentStart(list(nodes.values()), members, as_of)

    def _shipped(self, entity_id: str) -> GroupDefinition | None:
        """Return the shipped group that an ID stands for, with the user's members."""
        if not shipped_groups().for_entity(entity_id):
            return None
        return self._index.for_entity(entity_id)[0]

    def groups(
        self,
        name: str | None,
        *,
        source: str | None,
        member: str | None,
        as_of: date | None,
    ) -> GroupList:
        """Return the groups that match every argument. See ``Resolver.groups``."""
        member_id = None if member is None else self._member_id(member)
        found = self._index.find(
            None if name is None else self._known_name(name),
            source=source,
            member=member_id,
        )
        covered = [definition for definition in found if definition.list.covers(as_of)]
        if name is not None and found and not covered:
            members_on(found[0], as_of)  # Raises the error for the first list.
        if len(covered) < len(found):
            labels = [d.list.label for d in found if not d.list.covers(as_of)]
            labels = list(dict.fromkeys(labels))
            noun = "list does" if len(labels) == 1 else "lists do"
            warn_caller(
                f"{len(labels)} {noun} not go back to {as_of}, so the result leaves "
                f"out: {listed(labels)}"
            )
        opened = self._open(covered, as_of)
        if member_id is not None:
            opened = [group for group in opened if member_id in group.members()]
        return GroupList(opened)

    def group_of(
        self, values: Any, *, source: str, as_of: Any, from_system: str | None
    ) -> Any:
        """Return the group of each value. See ``Resolver.group_of``."""
        published = self._partition(source)
        column = Column.of(values)
        dated = _is_per_row_value(as_of)
        if dated and column.batch is None:
            raise ValueError("as_of is a column, so values must be one too")
        if as_of is not None and published.fixed:
            warn_caller(f"as_of is ignored for {published.label}: its groups are fixed")
            dated, as_of = False, None
        day = None if dated or as_of is None else read_date(as_of)
        if day is None and as_of is not None and not dated:
            raise ValueError(f"as_of={as_of!r} is not a date")
        if day is not None and published.history_from and not published.covers(day):
            raise GroupCoverageError(
                published.name,
                publisher=published.publisher,
                as_of=day,
                history_from=published.history_from,
            )
        days = read_dates(as_of, len(column.texts)) if dated else None

        definitions = [g for g in self._index.groups if g.list.id == published.id]
        placed: defaultdict[str, list[tuple[Member, str]]] = defaultdict(list)
        for definition in definitions:
            for member in definition.members:
                placed[member.key].append((member, definition.name))
        source = self._index.source_of(published)
        reading = read_column(
            column,
            resolver=self._resolver,
            index=self._index,
            published=published,
            members=placed.keys(),
            from_system=from_system,
            call=f'group_of(values, source="{source}", from_system="{{}}")',
        )
        notes = report_unread(
            column,
            reading,
            resolver=self._resolver,
            index=self._index,
            members=placed.keys(),
        )
        today = date.today()

        def group_on(text: str, day: date | None) -> str | None:
            """Return the group that holds a value on a day. None means today."""
            for member, name in placed.get(reading.keys.get(text, ""), ()):
                if published.fixed or member.holds_on(day or today):
                    return name
            return None

        if days is None:
            by_text = {text: group_on(text, day) for text in reading.counts}
            answers = [None if text is None else by_text[text] for text in column.texts]
        else:
            rows = list(zip(column.texts, days, strict=True))
            by_row: dict[tuple[str | None, date | None], str | None] = {}
            early = undated = 0
            for row, count in Counter(rows).items():
                text, on = row
                by_row[row] = None
                if text is None:
                    continue
                if on is None:
                    undated += count
                elif not published.covers(on):
                    early += count
                else:
                    by_row[row] = group_on(text, on)
            answers = [by_row[row] for row in rows]
            if early:
                notes.append(
                    f"{column.rows(early)} before {published.history_from}, the first "
                    "date of the list."
                )
            if undated:
                notes.append(f"{column.rows(undated)} without a date.")
        if notes:
            _warn_rows(f"{published.label} has no group for these", notes)
        return column.restore(answers, str)

    def _partition(self, source: str) -> PublishedList:
        """Return the one list that a source names, if it places a member once."""
        lists = self._index.lists(source)
        if len(lists) == 1 and lists[0].partition:
            return lists[0]
        publishers = {published.publisher for published in lists}
        usable = [
            f'  group_of(values, source="{self._index.source_of(published)}")'
            for publisher in sorted(publishers)
            for published in self._index.lists(publisher)
            if published.partition and published.publisher == publisher
        ]
        if len(lists) > 1:
            message = f"{source!r} has {len(lists)} lists"
        else:
            message = f"{lists[0].label} can place a country in several groups"
        if usable:
            message += ". These lists place each country once:\n" + "\n".join(usable)
        else:
            example = self._index.source_of(lists[0])
            message += (
                f', and group_of() needs one. See groups(source="{example}", '
                'member="Kenya") for the groups of a country'
            )
        raise ValueError(message)

    def _open(
        self, definitions: list[GroupDefinition], as_of: date | None
    ) -> list[Group]:
        """Read the members of groups on a date, and tell countries from other lines."""
        resolver = self._resolver
        members = [
            {member.key: member for member in members_on(definition, as_of)}
            for definition in definitions
        ]
        types = self._runner.entity_types_by_id(
            {
                member.entity_id
                for found in members
                for member in found.values()
                if member.entity_id
            }
        )
        opened = []
        for definition, found in zip(definitions, members, strict=True):
            countries, lines = [], []
            for key in sorted(found):
                is_country = types.get(key) == COUNTRY_TYPE
                (countries if is_country else lines).append(found[key])
            # Without any country, a member that no pack holds may be one.
            unknown = not countries and any(
                line.entity_id and line.entity_id not in types for line in lines
            )
            published = definition.list
            opened.append(
                Group(
                    id=definition.id,
                    name=definition.name,
                    publisher=published.publisher,
                    list_name=published.name or None,
                    edition=published.edition,
                    code=definition.code,
                    as_of=None if published.fixed else as_of,
                    url=published.url,
                    licence=published.licence,
                    _countries=None if unknown else tuple(countries),
                    _lines=tuple(lines),
                    _definition=definition,
                    _index=self._index,
                    _resolver=lambda: resolver,
                )
            )
        return opened

    def _known_name(self, name: str) -> str:
        """Return the name, or the ID of the group if only the packs hold the name."""
        if self._index.named(name):
            return name
        try:
            owners = name_owners(
                name, runner=self._runner, normalize=self._resolver._name_key
            )
        except sqlite3.Error as error:
            raise _unread(repr(name)) from error
        linked = [
            owner for owner in owners if self._index.for_entity(owner.record.entity_id)
        ]
        if len(linked) > 1:
            raise ambiguous_owners_error(linked)
        return linked[0].record.entity_id if linked else name

    def _member_id(self, text: str) -> str:
        """Resolve a member by exact ID, or else as ``resolve()`` does."""
        failure = None
        if isinstance(text, str):
            owners, failure = entity_owners(text, runner=self._runner)
            if len(owners) > 1:
                raise ambiguous_owners_error(owners)
            if owners:
                return owners[0].record.entity_id
        result = self._resolver._resolve_label(text)
        if result.is_resolved and result.entity_id is not None:
            return result.entity_id
        if result.is_ambiguous:
            raise AmbiguousResolutionError(
                candidates=list(result.candidates),
                hint="pass the entity_id of one of them as member",
            )
        if result.status == ResolutionStatus.ERROR:
            raise _resolution_error(text, result)
        if failure is not None:
            raise _unread(repr(text)) from failure
        raise EntityNotFoundError(f"no entity found for {text!r}")

    @cached_property
    def _index(self) -> GroupIndex:
        """The shipped groups, together with the groups in the user's own data."""
        shipped = shipped_groups()
        links = self._user_links()
        if not any(links.values()):
            return shipped
        held = {
            pack_id: self._runner.store_for_domain(pack_id).entity_types_by_id(
                {link.target_id for rows in links.values() for _, link in rows}
            )
            for pack_id in links
        }
        added: defaultdict[str, list[Sequence[str | None]]] = defaultdict(list)
        own: defaultdict[tuple[str, str], list[Sequence[str | None]]]
        own = defaultdict(list)
        for pack_id, rows in links.items():
            for entity_id, link in rows:
                row = (entity_id, link.valid_from, link.valid_until)
                target = link.target_id
                if known := shipped.for_entity(target):
                    added[known[0].id].append(row)
                    continue
                # A link means the entity in its own pack before one in another.
                owners = [pack_id] if target in held[pack_id] else []
                owners = owners or [other for other in links if target in held[other]]
                for owner in owners or [pack_id]:
                    own[owner, target].append(row)
        publishers = {pack_id: self._publisher(pack_id) for pack_id in links}
        return GroupIndex(
            (
                *(
                    replace(group, rows=(*group.rows, *added[group.id]))
                    if group.id in added
                    else group
                    for group in shipped.groups
                ),
                *(
                    self._own_group(target, tuple(rows), pack_id, publishers[pack_id])
                    for (pack_id, target), rows in sorted(own.items())
                ),
            ),
            (
                *load_catalogue().publishers,
                *(Publisher(name, ()) for name in set(publishers.values())),
            ),
        )

    def _user_links(self) -> Mapping[str, list[tuple[str, RelationRecord]]]:
        """Return the ``member_of`` links that do not come with resolvekit, by pack."""
        try:
            return {
                pack_id: self._runner.store_for_domain(pack_id).user_relations(
                    _RELATION
                )
                for pack_id in sorted(self._runner.available_packs)
            }
        except sqlite3.Error as error:
            raise _unread("the groups in your data") from error

    def _publisher(self, pack_id: str) -> str:
        """Name the module that holds the user's data in a pack, if there is one."""
        packs = (
            *self._resolver._loaded_modules.get(pack_id, ()),
            *(o for o in self._resolver._loaded_overlays if o.pack_id == pack_id),
        )
        modules = {pack.module_id for pack in packs if not is_shipped(pack)}
        return modules.pop() if len(modules) == 1 else pack_id

    def _own_group(
        self,
        entity_id: str,
        rows: tuple[Sequence[str | None], ...],
        pack_id: str,
        publisher: str,
    ) -> GroupDefinition:
        record: EntityRecord | None = self._runner.store_for_domain(pack_id).get_entity(
            entity_id
        )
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
            rows=rows,
        )


def _unread(text: str) -> ResolutionError:
    return ResolutionError(
        ResolutionStatus.ERROR, message=f"cannot look up {text}: a data file failed"
    )
