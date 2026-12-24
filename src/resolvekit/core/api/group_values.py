"""Reads a column of names or codes for ``Group.contains`` and ``group_of``.

The work is done on the distinct texts of the column.
"""

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from resolvekit.core.api.bulk.native import (
    _build_native,
    _BulkInput,
    _capture_input,
    _to_plain_list,
)
from resolvekit.core.api.output_spec import UNSET
from resolvekit.core.api.query.context import coerce_as_of
from resolvekit.core.groups import (
    GroupDefinition,
    GroupIndex,
    PublishedList,
    publisher_codes,
    read_label,
    same_region,
)
from resolvekit.core.linking.containment import COUNTRY_TYPE
from resolvekit.core.util.lookup_input import coerce_lookup_input

if TYPE_CHECKING:
    from resolvekit.core.api.resolver import Resolver

# How many names a message lists before it counts the rest.
_LISTED = 3
# How many values are tried in every code system to find the one they are from.
_SAMPLED = 5
_YEAR_DIGITS = 4


def listed(names: Sequence[str]) -> str:
    """Join the first few names, and count the rest."""
    rest = len(names) - _LISTED
    return "; ".join(names[:_LISTED]) + (f"; and {rest} more" if rest > 0 else "")


@dataclass(frozen=True, slots=True)
class Column:
    """A column of values as text, or one value.

    Attributes:
        batch: The input, or None for one value.
        texts: The text of each row, and None for a missing value.
    """

    batch: _BulkInput | None
    texts: list[str | None]

    @classmethod
    def of(cls, values: Any) -> Column:
        """Read a value or a column, in any shape that ``bulk()`` takes."""
        batch = None
        items = [values]
        if not isinstance(values, str) and isinstance(values, Iterable):
            batch = _capture_input(values)
            items = batch.items
        return cls(batch, [v if type(v) is str else _text(v) for v in items])

    def restore(self, answers: list[Any], item: type[bool] | type[str]) -> Any:
        """Return the answers in the shape of the input."""
        if self.batch is None:
            return answers[0]
        return _build_native(answers, self.batch, item=item)

    def rows(self, count: int) -> str:
        """Say a number of rows."""
        noun = "value" if self.batch is None else "row"
        return f"{count:,} {noun}{'' if count == 1 else 's'}"


@dataclass(frozen=True, slots=True)
class Reading:
    """What the distinct texts of a column stand for.

    Attributes:
        counts: Number of rows with each text.
        keys: Key of the entity or line that a text stands for. A text that is not
            there could not be read.
        ambiguous: Entity IDs that a text could mean, for a text with several.
        types: Entity type of each key that the packs hold.
        from_system: The code system that was given.
    """

    counts: Counter[str]
    keys: Mapping[str, str]
    ambiguous: Mapping[str, tuple[str, ...]]
    types: Mapping[str, str]
    from_system: str | None


def read_column(
    column: Column,
    *,
    resolver: Resolver,
    index: GroupIndex,
    published: PublishedList,
    members: Collection[str],
    from_system: str | None,
    call: str,
) -> Reading:
    """Find what each distinct text of a column stands for.

    Without a code system, a text is read as an exact key, then as the publisher's
    own name or code, then as ``bulk()`` reads it. A country wins a tie with another
    kind of place, because lists hold countries. A name that nothing else reads can
    be one that another publisher uses.

    Args:
        column: The values.
        resolver: Reads the names and codes that the publisher does not define.
        index: The groups of the resolver.
        published: The list whose publisher's names and codes come first.
        members: Keys of the members in question.
        from_system: Code system of the values. None means names, codes or IDs.
        call: The call to show in an error, with ``{}`` for the code system.

    Raises:
        ValueError: If a value has only digits and there is no code system.
    """
    runner = resolver._runner
    counts = Counter(text for text in column.texts if text is not None)
    publisher = published.publisher if published.shipped else None
    codes = {} if publisher is None else publisher_codes(publisher)
    keys: dict[str, str] = {}
    types: dict[str, str] = {}
    if from_system is None:
        digits = [text for text in counts if text.strip().isdecimal()]
        if digits:
            raise _digits_error(digits, resolver, index, call)
        types = runner.entity_types_by_id(set(counts))
    for text in counts:
        key = codes.get((from_system, text.strip()))
        if from_system is None:
            if text in types or text in members:
                key = text
            elif key is None and publisher is not None:
                key = read_label(text, publisher)
        if key is not None:
            keys[text] = key

    ambiguous: dict[str, tuple[str, ...]] = {}
    left = [text for text in counts if text not in keys]
    resolver._code_lookup.validate_system(from_system)
    if left:
        # The preference warns when no loaded module has countries.
        held = resolver._full_entity_types
        countries = held is None or COUNTRY_TYPE in held
        results = resolver._bulk_with_spec(
            values=left,
            spec=None,
            to=None,
            from_system=from_system,
            prefer_types=COUNTRY_TYPE if countries else UNSET,
        ).source
        for text, result in zip(left, results, strict=True):
            if result.is_resolved and result.entity_id is not None:
                keys[text] = result.entity_id
            elif result.is_ambiguous:
                ambiguous[text] = tuple(c.entity_id for c in result.candidates)
            elif from_system is None and (key := read_label(text)) is not None:
                keys[text] = key
    types |= runner.entity_types_by_id(set(keys.values()) - types.keys())
    return Reading(counts, keys, ambiguous, types, from_system)


def report_unread(
    column: Column,
    reading: Reading,
    *,
    resolver: Resolver,
    index: GroupIndex,
    members: Collection[str],
    group: GroupDefinition | None = None,
    as_of: date | None = None,
) -> list[str]:
    """Describe the rows that belong to no country, or that could not be read.

    Args:
        column: The values.
        reading: What they stand for.
        resolver: Finds the code system that unknown values are from.
        index: The groups that a line can be a member of.
        members: Keys of the members of the group, or of every group in the list.
        group: The group asked about, to find another definition of it.
        as_of: The date asked for.
    """
    notes = []
    unknown = [
        text
        for text in reading.counts
        if text not in reading.keys and text not in reading.ambiguous
    ]

    def count(texts: Iterable[str]) -> str:
        return column.rows(sum(reading.counts[text] for text in texts))

    if unknown:
        note = f"{count(unknown)} not recognized: {listed([*map(repr, unknown)])}."
        if reading.from_system is None:
            sample = unknown[:_SAMPLED]
            systems = _systems_of(sample, resolver, index, every=True)
            if systems:
                note += f' from_system="{systems[0]}" recognizes these codes.'
        notes.append(note)
    if reading.ambiguous:
        meanings = [
            f"{text!r} ({' or '.join(ids[:_LISTED])})"
            for text, ids in reading.ambiguous.items()
        ]
        notes.append(f"{count(reading.ambiguous)} ambiguous: {listed(meanings)}.")

    others = {
        text: key
        for text, key in reading.keys.items()
        if reading.types.get(key, COUNTRY_TYPE) != COUNTRY_TYPE
        and key not in members
        and not index.holding(key)
    }
    if others:
        named = [f"{text!r} ({key})" for text, key in others.items()]
        notes.append(
            f"{count(others)} for something other than a country: {listed(named)}."
        )

    lines = {
        text: key
        for text, key in reading.keys.items()
        if key not in members and _is_line(key, reading.types, index)
    }
    if lines:
        note = (
            f"{count(lines)} for no single country: {listed([*map(repr, lines)])}."
            " Another list counts them as members."
        )
        if group is not None:
            holders = Counter(
                holder
                for key in set(lines.values())
                for holder in index.holding(key)
                if holder.id != group.id
                and same_region(holder, group)
                and holder.list.covers(as_of)
            )
            if holders:
                [(holder, held)] = holders.most_common(1)
                opened = index.call(holder, as_of=None if holder.list.fixed else as_of)
                every = held == len(set(lines.values()))
                note = note.removesuffix(" Another list counts them as members.")
                note += f" {opened} counts {'them' if every else 'some of them'}."
        notes.append(note)
    return notes


def _is_line(key: str, types: Mapping[str, str], index: GroupIndex) -> bool:
    """Whether a published list has this key as a member that is no country."""
    if key in types:
        return types[key] != COUNTRY_TYPE and bool(index.holding(key))
    # A key that is no entity ID is a line that no pack has.
    return any(
        member.key == key and member.entity_id is None
        for group in index.holding(key)
        for member in group.members
    )


def _digits_error(
    texts: list[str], resolver: Resolver, index: GroupIndex, call: str
) -> ValueError:
    systems = _systems_of(texts[:_SAMPLED], resolver, index, every=False)
    message = (
        f"{texts[0]!r} is a number, and several code systems use numbers. Name the "
        f"system: {call.format(systems[0] if systems else 'iso_numeric')}"
    )
    if len(systems) > 1:
        message += f". Systems with these codes: {', '.join(systems)}"
    return ValueError(message)


def _systems_of(
    texts: list[str], resolver: Resolver, index: GroupIndex, *, every: bool
) -> list[str]:
    """Return the code systems that have most of these codes for members of groups.

    The systems that cover most members come first.

    Args:
        texts: The codes.
        resolver: Looks up the codes.
        index: The groups.
        every: Return only systems that have all of the codes.
    """
    runner = resolver._runner
    places = Counter(
        system
        for system in sorted(runner.available_code_systems)
        for text in texts
        if any(
            map(
                index.holding,
                runner.lookup_code(system, runner.normalize_code_value(system, text)),
            )
        )
    )
    most = len(texts) if every else max(places.values(), default=0)
    systems = [system for system, count in places.items() if count == most]
    if len(systems) > 1:
        keys = index.member_keys
        systems.sort(key=lambda system: -len(runner.codes_by_id(keys, system)))
    return systems


def _text(value: Any) -> str | None:
    pandas = sys.modules.get("pandas")
    if pandas is not None and (value is pandas.NA or value is pandas.NaT):
        return None
    return coerce_lookup_input(value)


def read_dates(as_of: Any, rows: int) -> list[date | None]:
    """Read a column of dates, one for each row.

    Raises:
        ValueError: If the length differs, or a value is a year or no date.
    """
    if len(as_of) != rows:
        raise ValueError(
            f"as_of has {len(as_of):,} dates for {rows:,} values; "
            "pass one date, or one for each value"
        )
    pandas = sys.modules.get("pandas")
    if pandas is not None and isinstance(as_of, pandas.Series):
        # Hashing a hundred thousand timestamps one by one is slow.
        codes, distinct = pandas.factorize(as_of)
        dates = [*map(read_date, distinct), None]  # A missing date has code -1.
        return [dates[code] for code in codes.tolist()]
    items = _to_plain_list(as_of)
    by_item = {item: read_date(item) for item in dict.fromkeys(items)}
    return [by_item[item] for item in items]


def read_date(value: Any) -> date | None:
    """Read one date. A missing one gives None.

    Raises:
        ValueError: If the value is a year. Groups change during a year, so the
            caller has to choose the day.
    """
    try:
        year = _text(value)
    except TypeError:  # A date.
        year = None
    if year is not None and len(year) == _YEAR_DIGITS and year.isdecimal():
        raise ValueError(
            f"as_of={value!r} is a year, and groups change during a year. Choose a "
            f'day, such as "{year}-12-31". For a column of years, pass '
            'as_of=[f"{year}-12-31" for year in years]'
        )
    if year is None and not isinstance(value, date):
        return None
    return coerce_as_of(value)
