"""What ``group()``, ``groups()`` and ``Group.history()`` return."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING, Any, NamedTuple, overload, override

from resolvekit.core.api._pivot import validate_scalar_pivot
from resolvekit.core.api.entities.containment import output_values
from resolvekit.core.api.groups import terms_of
from resolvekit.core.api.query.match_policy import warn_caller
from resolvekit.core.api.query.operation import Operation
from resolvekit.core.errors import OutputMissingError, ResolverError
from resolvekit.core.model._repr import escape, scoped_table
from resolvekit.core.util.row_notes import listed

if TYPE_CHECKING:
    from collections.abc import Mapping

    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.groups import (
        GroupDefinition,
        GroupIndex,
        Member,
        PublishedList,
        Reuse,
    )

# A longer list of groups prints one line for each published list.
_TABLE_ROWS = 60
# Width at which a cell of the printed table is cut. The last column is never cut
# in a table of groups, because it is code to copy.
_CELL_WIDTH = 36
_NAMES_WIDTH = 60


class Membership(NamedTuple):
    """One period in which a group had a member, from ``Group.history()``.

    Attributes:
        member: The member, as ``Group.members()`` returns it.
        valid_from: First day of membership. None if the source does not say.
        valid_until: First day after membership. None for a current member.
    """

    member: str
    valid_from: date | None
    valid_until: date | None


def _period_order(period: Membership) -> tuple[date, str, date]:
    return (
        period.valid_from or date.min,
        period.member,
        period.valid_until or date.max,
    )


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
            in your own data, like ``edition``, ``url``, ``licence``, ``reuse`` and
            ``read_on``.
        edition: The edition of the list. None if the publisher states none.
        code: The publisher's code for the group, if it has one.
        as_of: The date asked for. None means the day on which the group was opened,
            or a group whose members never change.
        url: Address of the source.
        licence: Licence of the source.
        reuse: What the terms of the source allow. ``"open"`` is any use, including
            commercial use, with credit at most. ``"restricted"`` asks for permission
            for some use. ``"unstated"`` means that the source gives no terms.
        read_on: Date on which the source was read.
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
    reuse: Reuse | None
    read_on: date | None
    # None when the resolver holds no countries, so nothing tells them apart.
    _countries: tuple[Member, ...] | None
    _lines: tuple[Member, ...]
    # Keys of the members that the user's data adds to a published group.
    _added: frozenset[str]
    _definition: GroupDefinition = field(compare=False)
    _index: GroupIndex = field(compare=False)
    _resolver: Callable[[], Resolver] = field(compare=False)
    # The name that the group was asked for by. None if it was asked for otherwise.
    _asked: str | None = field(default=None, compare=False)

    @property
    def citation(self) -> str:
        """The group, its size, its source and the licence of it, for a footnote."""
        published = self._definition.list
        dated = f" on {self.as_of}" if self.as_of else ""
        parts = [
            f"{self.name} ({_edition_cited(published)}): {self._size}{dated}.",
            _address(published),
            _licence(published),
        ]
        if self._added:
            noun = "member" if len(self._added) == 1 else "members"
            parts.append(
                f"Your own data adds {len(self._added)} {noun} that the publisher "
                "does not list."
            )
        return " ".join(filter(None, parts))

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
            },
            key=_period_order,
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
        first, so "Congo" is the Republic of the Congo for the OECD. The names that
        ``members(to="name")`` returns for the groups of the list come next. Other
        names are read as ``bulk()`` reads them.

        Every row is compared with the members on the date of the group. For a date in
        each row, use ``group_of(countries, source="EU Member states", as_of=dates)``,
        which gives None where a country was no member.

        A name that several places share is True if all of them are members.

        One ``ResolvekitWarning`` counts the rows that are False because the value was not
        recognized, could mean several places, is a line for no single country, such as
        "Africa unspecified", or is a country that the list leaves out although another
        definition of the group has it, such as Kosovo in the UN's Europe. It also
        names the values that were read by correcting their spelling, and the
        publisher's codes that are codes of another member too, such as the World
        Bank's "CHI".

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
            ResolverClosedError: If the resolver has been closed.
        """
        from resolvekit.core.api.group_values import contains

        return contains(self, values, from_system=from_system)

    def __repr__(self) -> str:
        edition = self._definition.list.edition_label
        parts = [self.name, ", ".join(filter(None, (self._source, edition)))]
        if self.as_of:
            parts.append(f"on {self.as_of}")
        parts.append(self._size)
        if self._added:
            parts.append(f"{len(self._added)} added by your data")
        if self.reuse and self.reuse != "open":
            parts.append(terms_of(self._definition.list))
        # An ID, or a name that no other group has, can hide the other definitions.
        for name in (self._asked or self.name, self.name):
            others = len(self._index.named(name)) - 1
            if others > 0:
                noun = "definition" if others == 1 else "definitions"
                call = f"groups({json.dumps(name, ensure_ascii=False)})"
                parts.append(f"{others} other {noun}, see {call}")
                break
        return f"<Group {' | '.join(parts)}>"

    def _bound(self, resolver: Callable[[], Resolver]) -> Group:
        """Return the group with another way to get the resolver that ``to`` reads."""
        return replace(self, _resolver=resolver)

    @property
    def _source(self) -> str:
        return self._definition.list.label

    @property
    def _size(self) -> str:
        """The number of members without those that the user's data adds."""
        lines = len(self._published(self._lines))
        if not self._countries:
            return f"{lines} {'member' if lines == 1 else 'members'}"
        count = len(self._published(self._countries))
        noun = "country or territory" if count == 1 else "countries and territories"
        text = f"{count} {noun}"
        if lines:
            text += f", {lines} other {'line' if lines == 1 else 'lines'}"
        return text

    def _published(self, members: tuple[Member, ...]) -> list[Member]:
        return [member for member in members if member.key not in self._added]

    def _cell(self, members: tuple[Member, ...]) -> str:
        """Count members for a table, with those from the user's data apart."""
        published = len(self._published(members))
        added = len(members) - published
        return f"{published} + {added} yours" if added else str(published or "")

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


def _edition_cited(published: PublishedList) -> str:
    """Name a list, who gave the copy that was read, and the edition."""
    text = published.label
    if published.via:
        text += f", as given by {published.via}"
    if published.edition:
        text += f", edition {published.edition}"
    return text


def _address(published: PublishedList) -> str:
    if not published.url:
        return ""
    read = f" (read {published.read})" if published.read else ""
    return f"{published.url}{read}."


def _licence(published: PublishedList) -> str:
    return f"Licence: {published.licence}." if published.licence else ""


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

    @property
    def citation(self) -> str:
        """The source and the licence of each list, one line for each."""
        lists = dict.fromkeys(group._definition.list for group in self._groups)
        return "\n".join(
            " ".join(
                filter(
                    None,
                    (f"{_edition_cited(one)}.", _address(one), _licence(one)),
                )
            )
            for one in lists
        )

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
        heading = ["Name", "Source", "Edition", "Reuse"]
        rows = [[*heading, "Countries", "Other lines", "Open with"]]
        for group in self._groups:
            rows.append(
                [
                    group.name,
                    group._source,
                    group._definition.list.edition_label,
                    group.reuse or "",
                    group._cell(group._countries or ()),
                    group._cell(group._lines),
                    group._index.call(group._definition, as_of=group.as_of),
                ]
            )
        if not lines and all(group._countries for group in self._groups):
            for row in rows:
                del row[5]
        count = len(self._groups)
        return f"{count} {'group' if count == 1 else 'groups'}", rows

    def _overview(self) -> tuple[str, list[list[str]]]:
        by_list: defaultdict[tuple[str, str, str], list[str]] = defaultdict(list)
        for group in self._groups:
            edition = group._definition.list.edition_label
            by_list[group._source, edition, group.reuse or ""].append(group.name)
        rows = [["Source", "Edition", "Reuse", "Groups", "Names"]]
        rows += [
            [*of_list, str(len(names)), _shorten(", ".join(names), _NAMES_WIDTH)]
            for of_list, names in by_list.items()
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
