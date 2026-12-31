"""``Group.contains`` and ``group_of``: the group of a value, or of each row.

The work is done on the distinct texts of the column.
"""

from __future__ import annotations

import weakref
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, NamedTuple

from resolvekit._core.api.bulk.native import _is_per_row_value, check_same_index
from resolvekit._core.api.group_columns import (
    Cell,
    Column,
    DatedColumn,
    read_date,
    read_dates,
)
from resolvekit._core.api.groups import warn_terms
from resolvekit._core.api.output_spec import UNSET
from resolvekit._core.api.query.match_policy import warn_caller
from resolvekit._core.api.query.operation import Operation
from resolvekit._core.engine.tier_utils import EXACT_TIERS
from resolvekit._core.errors import GroupCoverageError
from resolvekit._core.groups import (
    GroupDefinition,
    GroupIndex,
    Member,
    PublishedList,
    publisher_codes,
    publisher_labels,
    read_label,
)
from resolvekit._core.groups.lookup import name_key
from resolvekit._core.linking.containment import COUNTRY_TYPE
from resolvekit._core.model import ReasonCode, ResolutionResult
from resolvekit._core.model.min_tier import winning_match
from resolvekit._core.util.row_notes import (
    ambiguous_note,
    corrected_note,
    listed,
    row_message,
)

if TYPE_CHECKING:
    from resolvekit._core.api.group import Group
    from resolvekit._core.api.groups import GroupFinder
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.engine.interfaces import ResolverBackend

# How many values are tried in every code system to find the one they are from. Each
# one takes about half a millisecond.
_SAMPLED = 100
# How many texts a resolver remembers. Each one takes about 100 bytes.
_REMEMBERED = 50_000

# The periods of each member of a list, by its key, with the group of each period.
type Placements = Mapping[str, tuple[tuple[Member, GroupDefinition], ...]]


class Match(NamedTuple):
    """What the matching of one text found.

    Attributes:
        ids: The entity, or the entities that an ambiguous text could mean.
        ambiguous: Whether the text could mean several entities.
        exact: Whether every entity has the text as a name or a code.
        corrected: Whether the entity was found by correcting the spelling.
        decided: Whether the match() of a capability named an entity for the text.
        rejected_in: The domains in which one said that the text names no entity.
    """

    ids: tuple[str, ...] = ()
    ambiguous: bool = False
    exact: bool = False
    corrected: bool = False
    decided: bool = False
    rejected_in: frozenset[str] = frozenset()

    @classmethod
    def of(cls, result: ResolutionResult) -> Match:
        answers = result._capability_answers
        said: dict[str, Any] = {}
        if answers is not None and answers.answered:
            said = {
                "decided": answers.exact and not _NAMED.isdisjoint(result.reasons),
                "rejected_in": answers.rejected_domains,
            }
        if result.is_resolved and result.entity_id is not None:
            match = winning_match(result)
            corrected = match.is_spelling_correction
            exact = match.match_tier in EXACT_TIERS and not corrected
            return cls((result.entity_id,), exact=exact, corrected=corrected, **said)
        if not result.is_ambiguous:
            return cls(**said)
        found = (
            *result.candidates,
            *result._unlisted_exact,
            *result._explicit_candidates,
        )
        return cls(
            tuple(dict.fromkeys(one.entity_id for one in found)),
            ambiguous=True,
            exact=_UNCLEAR.isdisjoint(result.reasons)
            and all(
                one.match_tier in EXACT_TIERS and not one.is_spelling_correction
                for one in found
            ),
            **said,
        )

    def overrules(self, key: str, runner: ResolverBackend) -> bool:
        """Whether a custom capability contradicts that the text stands for *key*.

        A rejection counts in its own domains. A line that no domain holds is
        rejected when all of them are.
        """
        if self.decided or not self.rejected_in:
            return self.decided
        if runner.available_packs <= self.rejected_in:
            return True
        return any(
            runner.store_for_domain(domain).get_entity(key) is not None
            for domain in runner.available_packs & self.rejected_in
        )


# The candidates may be incomplete, or capabilities disagree about them.
_UNCLEAR = frozenset(
    {ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE, ReasonCode.CAPABILITY_CONFLICT}
)
# The match() of a capability named an entity.
_NAMED = frozenset(
    {
        ReasonCode.CAPABILITY_MATCH,
        ReasonCode.CAPABILITY_CONFLICT,
        ReasonCode.CAPABILITY_UNKNOWN_ENTITY,
    }
)


class TextMatcher:
    """Matches texts as ``bulk()`` does, and remembers what it found.

    A column is often compared with several groups, one call after the other. What a
    text means does not depend on the group. A resolver keeps one ``TextMatcher``.
    """

    def __init__(self, resolver: Resolver) -> None:
        self._resolver_ref = weakref.ref(resolver)
        # What each text means, by code system.
        self._known: dict[str | None, dict[str, Match]] = {}
        # Many texts mean the same place, and share one object.
        self._matches: dict[Match, Match] = {}
        self._generation: int | None = None
        # Closing the resolver runs these once no call is active.
        resolver._leases.callback(self._known.clear)
        resolver._leases.callback(self._matches.clear)

    @property
    def _resolver(self) -> Resolver:
        # The resolver keeps this object, so a strong reference would be a cycle.
        resolver = self._resolver_ref()
        assert resolver is not None, "only the resolver itself uses this object"
        return resolver

    def match(self, texts: Sequence[str], from_system: str | None) -> dict[str, Match]:
        """Return what each text means. ``from_system`` is as in ``bulk()``."""
        if not texts:
            return {}
        self._drop_if_cleared()
        # Another thread can empty the store during the call, so one read decides.
        known = self._known.get(from_system, {})
        found = {text: known.get(text) for text in texts}
        new = [text for text, match in found.items() if match is None]
        matches = {text: match for text, match in found.items() if match is not None}
        if not new:
            return matches
        resolver = self._resolver
        # The preference warns when no loaded module has countries.
        held = resolver._context_checks.known_types()
        countries = held is None or COUNTRY_TYPE in held
        results = resolver.bulk(
            values=new,
            from_system=from_system,
            prefer_types=COUNTRY_TYPE if countries else UNSET,
        ).source
        room = _REMEMBERED if self._can_remember() else 0
        stored = sum(map(len, self._known.values()))
        if stored + len(new) > room:
            self._clear()
            stored = 0
        known = self._known.setdefault(from_system, {})
        for text, result in zip(new, results, strict=True):
            matches[text] = match = Match.of(result)
            # Any other failure has raised an error.
            if stored < room and not result._pack_failures:
                known[text] = self._matches.setdefault(match, match)
                stored += 1
        return matches

    def _clear(self) -> None:
        self._known.clear()
        self._matches.clear()

    def _can_remember(self) -> bool:
        """Whether the same text always gives the same match.

        A resolver without a query cache asked for none, a custom capability can change
        its answer, and a time limit can cut the evidence short.
        """
        flow = self._resolver._resolve_flow
        return (
            self._resolver._query_cache is not None
            and flow.capabilities is None
            and flow.budget(None) is None
        )

    def _drop_if_cleared(self) -> None:
        cache = self._resolver._query_cache
        generation = None if cache is None else cache._generation
        if generation != self._generation:
            self._clear()
            self._generation = generation


class Reading(NamedTuple):
    """What the distinct texts of a column stand for.

    Attributes:
        counts: Number of rows with each text.
        keys: Key of the entity or line that a text stands for. A text that is not
            there could not be read.
        ambiguous: Entity IDs that a text could mean, for a text with several.
        from_system: The code system that was given.
        ties: The ambiguous texts that each of their entities has as a name or code.
        corrected: The texts that were read by correcting the spelling.
        others: For a code of the publisher that is also the code of another member of
            the list, the key of that member.
    """

    counts: Counter[str]
    keys: Mapping[str, str]
    ambiguous: Mapping[str, tuple[str, ...]]
    from_system: str | None
    ties: Collection[str] = frozenset()
    corrected: Collection[str] = frozenset()
    others: Mapping[str, str] = MappingProxyType({})

    def on(self, day: date, placed: Placements) -> Reading:
        """Read the codes that two members of the list share as on one day.

        The publisher's own code comes first, unless only the other member holds.
        ``others`` keeps the codes for which both hold.
        """
        if not self.others:
            return self
        switched = {
            text: other
            for text, other in self.others.items()
            if self.keys[text] in placed
            and group_on(placed, self.keys[text], day) is None
            and group_on(placed, other, day) is not None
        }
        both = {
            text: other
            for text, other in self.others.items()
            if text not in switched and group_on(placed, other, day) is not None
        }
        return self._replace(keys={**self.keys, **switched}, others=both)

    def meanings(self, text: str) -> tuple[str, ...]:
        """Return the keys that a text certainly stands for one of."""
        if (key := self.keys.get(text)) is not None:
            return (key,)
        return self.ambiguous[text] if text in self.ties else ()


def group_on(placed: Placements, key: str, day: date) -> str | None:
    """Return the name of the group that holds a member of a list on a day."""
    for member, group in placed.get(key, ()):
        if group.list.fixed or member.holds_on(day):
            return group.name
    return None


def contains(group: Group, values: Any, *, from_system: str | None) -> Any:
    """Tell which values are members of a group. See ``Group.contains``."""
    column = Column.of(values)
    held = (*(group._countries or ()), *group._lines)
    members = {member.entity_id or member.key for member in held}
    published = group._definition.list
    with group._resolver() as resolver, Operation(resolver):
        reading = read_column(
            column,
            resolver=resolver,
            index=group._index,
            published=published,
            from_system=from_system,
            call='contains(values, from_system="{}")',
        ).on(group.as_of or date.today(), group._index.placements(published.id))
        inside = {
            text
            for text in reading.counts
            if (keys := reading.meanings(text)) and members.issuperset(keys)
        }
        outside = {
            text: count for text, count in reading.counts.items() if text not in inside
        }
        notes = report_unread(
            column,
            reading,
            rows=outside,
            resolver=resolver,
            index=group._index,
            members=members,
            group=group._definition,
            as_of=group.as_of,
        )
        guesses = report_guesses(
            column,
            reading,
            shared={text: reading.counts[text] for text in reading.others},
            resolver=resolver,
            index=group._index,
        )
    name = f"{group.name} ({group._source})"
    warn_rows(name, "counts these as False", notes, guesses)
    return column.answer(dict.fromkeys(inside, True), item=bool)


def group_of(
    finder: GroupFinder,
    values: Any,
    published: PublishedList,
    *,
    as_of: Any,
    from_system: str | None,
) -> Any:
    """Return the group of each value in a list. See ``Resolver.group_of``."""
    column = Column.of(values)
    dated = _is_per_row_value(as_of) or isinstance(as_of, (list, tuple))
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
            single_edition=published.single_edition,
        )
    placed = finder._index.placements(published.id)
    periods = cells = None
    if dated and column.batch is not None:
        check_same_index(as_of, column.batch.index, "as_of")
        changes = {
            on
            for held in placed.values()
            for member, _ in held
            for on in (member.valid_from, member.valid_until)
            if on is not None
        }
        if published.history_from is not None:
            changes.add(published.history_from)
        periods = read_dates(as_of, column.size, changes)
        cells = DatedColumn.of(column, periods)
    source = finder._index.source_of(published)
    reading = read_column(
        column,
        resolver=finder._resolver,
        index=finder._index,
        published=published,
        from_system=from_system,
        call=f'group_of(values, source="{source}", from_system="{{}}")',
    )
    today = date.today()
    unplaced: Counter[str] = Counter()
    answered: Counter[str] = Counter()
    shared: Counter[str] = Counter()
    early = undated = 0

    def answer(text: str, on: date, count: int) -> str | None:
        """Return the group that holds a value on a day, and count its rows."""
        here = reading.on(on, placed) if text in reading.others else reading
        keys = here.meanings(text)
        group = group_on(placed, keys[0], on) if keys else None
        if len(keys) > 1 and any(group_on(placed, k, on) != group for k in keys[1:]):
            group = None
        (unplaced if group is None else answered)[text] += count
        if text in here.others:
            shared[text] += count
        return group

    if periods is None or cells is None:
        by_text = {
            text: answer(text, day or today, count)
            for text, count in reading.counts.items()
        }
        answers = column.answer(by_text, item=str)
        left_out = [*unplaced]
    else:
        by_cell: dict[Cell, str | None] = {}
        for cell, count in cells.counts.items():
            text, period = cell
            if text is None:
                continue
            if period == len(periods.days):
                undated += count
            elif not published.covers(on := periods.days[period]):
                early += count
            else:
                by_cell[cell] = answer(text, on, count)
        answers = cells.answer(by_cell)
        left_out = cells.in_order(
            {cell for cell, group in by_cell.items() if group is None}
        )

    notes = report_unread(
        column,
        reading,
        rows={
            text: left
            for text, count in reading.counts.items()
            if (left := count - answered[text])
        },
        resolver=finder._resolver,
        index=finder._index,
        members=placed.keys(),
    )
    if early and published.single_edition:
        notes.append(
            f"{column.number(early)} before {published.history_from}. resolvekit "
            "has only the current edition of the list. Leave out as_of to use it."
        )
    elif early:
        notes.append(
            f"{column.number(early)} before {published.history_from}, the first "
            "date of the list."
        )
    if undated:
        notes.append(f"{column.number(undated)} without a date.")
    # A list with one group, such as the EU, leaves out most countries by design.
    if unplaced and sum(g.list.id == published.id for g in finder._index.groups) > 1:
        keys = {t: reading.keys[t] for t in left_out if t in reading.keys}
        types = finder.entity_types(set(keys.values()))
        outside = [
            text
            for text, key in keys.items()
            if key in placed or types.get(key) == COUNTRY_TYPE
        ]
        if outside:
            count = column.number(sum(unplaced[text] for text in outside))
            notes.append(
                f"{count} for countries that are in none of its groups"
                f"{' on that date' if as_of is not None else ''}: "
                f"{listed([*map(repr, outside)])}."
            )
    guesses = report_guesses(
        column, reading, shared=shared, resolver=finder._resolver, index=finder._index
    )
    warn_terms([published])
    warn_rows(published.label, "has no group for these", notes, guesses)
    return answers


def read_column(
    column: Column,
    *,
    resolver: Resolver,
    index: GroupIndex,
    published: PublishedList,
    from_system: str | None,
    call: str,
) -> Reading:
    """Find what each distinct text of a column stands for.

    Without a code system, a text is read as an exact key, then as the publisher's
    own name or code, then as the canonical name of a member of the list, then as
    ``bulk()`` reads it. A code of the publisher that is also the code of another
    member of the list goes to ``Reading.others`` too. A country wins a tie with
    another kind of place, because lists hold countries. What is left can be a name
    that another publisher uses, or a code in the system of the list. What an exact
    custom capability decides about a text comes before all of these.

    Args:
        column: The values.
        resolver: Reads the names and codes that the publisher does not define.
        index: The groups of the resolver.
        published: The list whose publisher's names and codes come first. Every group
            of the list reads a text in the same way.
        from_system: Code system of the values. None means names, codes or IDs.
        call: The call to show in an error, with ``{}`` for the code system.

    Raises:
        ValueError: If a value has only digits, there is no code system, and no
            capability decided the value.
    """
    finder = resolver._group_finder
    counts = column.counts
    capabilities = resolver._resolve_flow.capabilities
    publisher = published.publisher if published.shipped else None
    codes = {} if publisher is None else publisher_codes(publisher)
    coded = {
        text: key
        for text in (counts if codes else ())
        if (key := codes.get((from_system, text.strip()))) is not None
    }
    keys: dict[str, str] = {}
    members = index.placements(published.id)
    if from_system is None:
        digits = [text for text in counts if text.strip().isdecimal()]
        if digits and capabilities is not None and capabilities.overrides:
            said = finder.texts.match(digits, None)
            digits = [t for t in digits if not (said[t].decided or said[t].rejected_in)]
        if digits:
            raise _digits_error(digits, resolver, index, call)
        ids = finder.entity_types(counts.keys()).keys()
        names = finder.member_names(published.id)
        labels = {} if publisher is None else publisher_labels(publisher)
        for text in counts:
            if text in ids or text in members:
                keys[text] = text
            elif text in coded:
                keys[text] = coded[text]
            else:
                name = name_key(text)
                if (key := labels.get(name) or names.get(name)) is not None:
                    keys[text] = key
    else:
        keys.update(coded)

    resolver._code_lookup.validate_system(from_system)
    runner = finder._runner
    if capabilities is not None and (
        capabilities.decides if from_system is None else capabilities.overrides
    ):
        matches = finder.texts.match([*counts], from_system)
        overruled = {
            text for text, key in keys.items() if matches[text].overrules(key, runner)
        }
        keys = {text: key for text, key in keys.items() if text not in overruled}
        coded = {text: key for text, key in coded.items() if text not in overruled}
        left = [text for text in counts if text not in keys]
    else:
        left = [text for text in counts if text not in keys]
        matches = finder.texts.match([*coded, *left], from_system)
    others = {
        text: match.ids[0]
        for text, key in coded.items()
        if (match := matches[text]).exact
        and not match.ambiguous
        and match.ids[0] != key
        and match.ids[0] in members
    }

    ambiguous: dict[str, tuple[str, ...]] = {}
    for text in left:
        match = matches[text]
        if match.ambiguous:
            ambiguous[text] = match.ids
        elif match.ids:
            [keys[text]] = match.ids
        elif from_system is None:
            key = read_label(text)
            if key is None and published.code_system is not None:
                found = _with_code(text, published.code_system, resolver)
                key = found[0] if len(found) == 1 else None
            if key is not None and not match.overrules(key, runner):
                keys[text] = key
    return Reading(
        counts,
        keys,
        ambiguous,
        from_system,
        ties={text for text in ambiguous if matches[text].exact},
        corrected=[text for text in left if matches[text].corrected],
        others=others,
    )


def report_unread(
    column: Column,
    reading: Reading,
    *,
    rows: Mapping[str, int],
    resolver: Resolver,
    index: GroupIndex,
    members: Collection[str],
    group: GroupDefinition | None = None,
    as_of: date | None = None,
) -> list[str]:
    """Describe the rows without a group that may be wrong.

    These rows belong to no country, could not be read, or have a country that the
    list leaves out.

    Args:
        column: The values.
        reading: What they stand for.
        rows: Number of rows without a group for each text. Every text that has one in
            all of its rows is left out.
        resolver: Finds the code system that unknown values are from.
        index: The groups that a line can be a member of.
        members: Keys of the members of the group, or of every group in the list.
        group: The group asked about, to find another definition of it.
        as_of: The date asked for.
    """
    notes = []
    unknown = [
        text
        for text in rows
        if text not in reading.keys and text not in reading.ambiguous
    ]

    def count(texts: Iterable[str]) -> str:
        return column.number(sum(rows[text] for text in texts))

    if unknown:
        note = f"{count(unknown)} not recognized: {listed([*map(repr, unknown)])}."
        if reading.from_system is None:
            systems = _systems_of(unknown[:_SAMPLED], resolver, index)
            if systems:
                system, codes = systems[0]
                those = "these codes"
                if len(codes) < len(unknown):
                    those = listed([*map(repr, codes)])
                note += f' from_system="{system}" recognizes {those}.'
        notes.append(note)
    ambiguous = {text: ids for text, ids in reading.ambiguous.items() if rows.get(text)}
    if ambiguous:
        notes.append(ambiguous_note(count(ambiguous), ambiguous.items()))

    outside = {
        text: key
        for text, key in reading.keys.items()
        if key not in members and text in rows
    }
    if not outside:
        return notes
    types = resolver._group_finder.entity_types(set(outside.values()))
    # False is the whole answer for a member on another date.
    former = {member.key for member in group.members} if group else members
    outside = {text: key for text, key in outside.items() if key not in former}
    countries = {
        text: key for text, key in outside.items() if types.get(key) == COUNTRY_TYPE
    }
    others = {
        text: key
        for text, key in outside.items()
        if key in types and text not in countries and not index.holding(key)
    }
    if others:
        named = [f"{text!r} ({key})" for text, key in others.items()]
        notes.append(
            f"{count(others)} for something other than a country: {listed(named)}."
        )

    line_keys = _line_keys(set(outside.values()), types, index)
    lines = {text: key for text, key in outside.items() if key in line_keys}
    if lines:
        note = f"{count(lines)} for no single country: {listed([*map(repr, lines)])}."
        found = [] if group is None else _elsewhere(line_keys, group, index, as_of)
        call = _best_call(found, line_keys, index, as_of)
        notes.append(note + (call or " Another list counts them as members."))
    if group is not None:
        found, omitted = _omitted(
            set(countries.values()), group, resolver, index, as_of
        )
        left_out = {text: key for text, key in countries.items() if key in omitted}
        if left_out:
            call = _best_call(found, omitted, index, as_of)
            notes.append(
                f"{count(left_out)} for countries that the list leaves out: "
                f"{listed([*map(repr, left_out)])}.{call}"
            )
    return notes


def report_guesses(
    column: Column,
    reading: Reading,
    *,
    shared: Mapping[str, int],
    resolver: Resolver,
    index: GroupIndex,
) -> list[str]:
    """Describe the rows whose value was read in a way that the user should check.

    Args:
        column: The values.
        reading: What they stand for.
        shared: Number of rows for each code of the publisher that is also the code of
            another member of the list on the date.
        resolver: Gives the names of the entities.
        index: Gives the names of the publisher's own lines.
    """
    if not reading.corrected and not shared:
        return []
    keys = {reading.keys[text] for text in (*reading.corrected, *shared)}
    keys |= {reading.others[text] for text in shared}
    names = resolver._runner.canonical_names_by_id(keys)

    def name(key: str) -> str:
        if key in names:
            return names[key]
        line = index.own_line(key)
        return line.label if line and line.label else key

    notes = []
    if reading.corrected:
        rows = column.number(sum(reading.counts[text] for text in reading.corrected))
        readings = [(text, reading.keys[text]) for text in reading.corrected]
        notes.append(corrected_note(rows, readings, name))
    if shared:
        read = [
            f"{text!r} read as {name(reading.keys[text])}, also a code of "
            f"{name(reading.others[text])}"
            for text in shared
        ]
        rows = column.number(sum(shared.values()))
        notes.append(f"{rows} with a code that has two meanings: {listed(read)}.")
    return notes


def warn_rows(name: str, answer: str, notes: list[str], guesses: list[str]) -> None:
    """Issue one warning about rows without a group and rows that need a check."""
    if message := row_message(name, answer, notes, guesses):
        warn_caller(message)


def _line_keys(
    keys: Collection[str], types: Mapping[str, str], index: GroupIndex
) -> set[str]:
    """Return the keys that a published list has as members that are no country."""
    held = {key for key in keys if key in types and types[key] != COUNTRY_TYPE}
    lines = {key for key in held if index.holding(key)}
    # A key that is no entity ID is a line that no pack has.
    unknown = {key for key in keys if key not in types}
    groups = {group.id: group for key in unknown for group in index.holding(key)}
    return lines | {
        member.key
        for group in groups.values()
        for member in group.members
        if member.entity_id is None and member.key in unknown
    }


def _elsewhere(
    keys: Collection[str], group: GroupDefinition, index: GroupIndex, as_of: date | None
) -> list[tuple[GroupDefinition, set[str]]]:
    """Return the other definitions of a group that have any of these members.

    Each one comes with the members it has. The default lists and the publishers with
    most groups come first.
    """
    day = as_of or date.today()
    named = {one.id: one for name in group.all_names for one in index.named(name)}
    if group.defines is not None:
        named |= {one.id: one for one in index.find(group.defines)}
    named.pop(group.id, None)
    held = {
        one.id: {
            member.key
            for member in one.members
            if member.key in keys and (one.list.fixed or member.holds_on(day))
        }
        for one in named.values()
        if one.list.covers(as_of)
    }
    if not any(held.values()):
        return []
    return [(one, held[one.id]) for one in index.find() if held.get(one.id)]


def _best_call(
    found: list[tuple[GroupDefinition, set[str]]],
    keys: Collection[str],
    index: GroupIndex,
    as_of: date | None,
) -> str:
    """Name the definition that has most of the members. Empty if none has any."""
    if not found:
        return ""
    holder, held = max(found, key=lambda one: len(one[1]))
    call = index.call(holder, as_of=None if holder.list.fixed else as_of)
    return f" {call} counts {'them' if len(held) == len(keys) else 'some of them'}."


def _omitted(
    keys: Collection[str],
    group: GroupDefinition,
    resolver: Resolver,
    index: GroupIndex,
    as_of: date | None,
) -> tuple[list[tuple[GroupDefinition, set[str]]], set[str]]:
    """Find the countries that a list leaves out, and that may belong in a group.

    Those are in no group of the list on the date, although another definition of the
    group has them, or the packs have them in the region that the group defines. Kenya
    is in no group of the list of NATO's members, and that is the whole answer.

    Returns:
        The other definitions with the members they have, and the keys of the countries.
    """
    placed = index.placements(group.list.id)
    day = as_of or date.today()
    unplaced = {key for key in keys if group_on(placed, key, day) is None}
    if not unplaced:
        return [], set()
    found = _elsewhere(unplaced, group, index, as_of)
    omitted = set().union(*(held for _, held in found))
    if group.defines is not None:
        omitted |= resolver._group_finder.loaded.inside(group.defines, as_of) & unplaced
    return found, omitted


def _digits_error(
    texts: list[str], resolver: Resolver, index: GroupIndex, call: str
) -> ValueError:
    systems = [system for system, _ in _systems_of(texts[:_SAMPLED], resolver, index)]
    message = (
        f"{texts[0]!r} is a number, and several code systems use numbers. Name the "
        f"system: {call.format(systems[0] if systems else 'iso_numeric')}"
    )
    if len(systems) > 1:
        message += f". Systems with these codes: {', '.join(systems)}"
    return ValueError(message)


def _systems_of(
    texts: list[str], resolver: Resolver, index: GroupIndex
) -> list[tuple[str, list[str]]]:
    """Return the code systems that have most of these codes for members of groups.

    Returns:
        Each system with the codes that it has. The systems that cover most members
        come first.
    """
    runner = resolver._runner
    stores = [runner.store_for_domain(pack) for pack in sorted(runner.available_packs)]
    codes: dict[str, list[str]] = {
        system: [] for system in sorted(runner.available_code_systems)
    }
    for text in texts:
        # Most systems write a code in the same way, so few lookups cover them all.
        forms: defaultdict[str, set[str]] = defaultdict(set)
        for system in codes:
            forms[runner.normalize_code_value(system, text)].add(system)
        found = {
            system
            for form, systems in forms.items()
            for store in stores
            for key, system in store.lookup_code_any(form)
            if system in systems and index.holding(key)
        }
        for system in found:
            codes[system].append(text)
    most = max(map(len, codes.values()), default=0)
    systems = [(system, found) for system, found in codes.items() if found]
    systems = [(system, found) for system, found in systems if len(found) == most]
    if len(systems) > 1:
        keys = index.member_keys
        systems.sort(key=lambda one: -len(runner.codes_by_id(keys, one[0])))
    return systems


def _with_code(text: str, system: str, resolver: Resolver) -> list[str]:
    """Return the IDs of the entities that have a code."""
    runner = resolver._runner
    return runner.lookup_code(system, runner.normalize_code_value(system, text))
