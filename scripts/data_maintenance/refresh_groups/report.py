"""The summary of a refresh, in Markdown that can serve as a pull request body.

Text that comes from a source is written with ``code_span`` or ``link``, so that
GitHub reads no mention, closing keyword, image or link in it.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

from resolvekit.builder.group_snapshots import (
    GroupSnapshot,
    ListSnapshot,
    MemberSnapshot,
)
from scripts.data_maintenance.refresh_groups.packs import Packs
from scripts.data_maintenance.refresh_groups.update import held_on

_JOINED, _LEFT = "joined", "left"


@dataclass(slots=True)
class Outcome:
    """What a refresh did.

    Attributes:
        changes: The old and new version of each list that a source gives and that
            changed. The old version of a new list is None.
        failures: Why a list was not refreshed, by the IDs of the lists.
        scheduled: The list, the group and the line of each member that a source still
            has, although a person entered the day on which it leaves.
        checked: Number of lists that were read.
    """

    changes: list[tuple[ListSnapshot | None, ListSnapshot]] = field(
        default_factory=list
    )
    failures: dict[str, str] = field(default_factory=dict)
    scheduled: list[tuple[ListSnapshot, GroupSnapshot, MemberSnapshot]] = field(
        default_factory=list
    )
    checked: int = 0


def code_span(text: str) -> str:
    """Return text as Markdown code on one line, whatever characters it has."""
    text = " ".join(text.split())
    runs = [len(run) for run in re.findall("`+", text)]
    if not runs:
        return f"`{text}`"
    # Only a run of the same length closes the span.
    fence = "`" * (max(runs) + 1)
    return f"{fence} {text} {fence}"


def link(url: str) -> str:
    """Return an address, which has no spaces, as a Markdown link."""
    return f"<{url.replace('<', '%3C').replace('>', '%3E')}>"


def summarize(outcome: Outcome, packs: Packs, *, today: date) -> str:
    """Return the summary of a refresh by list and group."""
    lines = [
        "# Group lists",
        "",
        f"Lists read: {outcome.checked}. Changed: {len(outcome.changes)}.",
    ]
    if outcome.failures:
        lines += ["", "## Not refreshed", ""]
        lines += [
            f"- {lists}: {code_span(why)}" for lists, why in outcome.failures.items()
        ]
    for old, new in outcome.changes:
        lines += ["", f"## {new.publisher}: {new.name} (`{new.id}`)", ""]
        if old is None:
            edition = (
                f"edition {code_span(new.edition)}"
                if new.edition
                else "no edition stated"
            )
            lines += [f"New list, {edition}, from {link(new.url)}.", ""]
            lines += [
                f"- {code_span(group.name)} ({len(held_on(group, today))})"
                for group in new.groups
            ]
        else:
            lines += _changes(old, new, packs, today) or [
                "- Only names or notes changed"
            ]
    if outcome.scheduled:
        lines += ["", "## Scheduled ends that the sources do not have yet", ""]
        lines += [
            f"- {code_span(packs.name(member))} in {code_span(group.name)} "
            f"(`{snapshot.id}`), until {member.valid_until}"
            for snapshot, group, member in outcome.scheduled
        ]
    return "\n".join(lines) + "\n"


def describe_due(lists: Sequence[ListSnapshot]) -> list[str]:
    """Return the section on the lists that are due for a check, if there are any."""
    if not lists:
        return []
    return [
        "",
        "## Due for a check",
        "",
        *(f"- {one.id}, since {one.check_after}: {link(one.url)}" for one in lists),
    ]


def _changes(
    old: ListSnapshot, new: ListSnapshot, packs: Packs, today: date
) -> list[str]:
    lines = []
    if (old.edition, old.published) != (new.edition, new.published):
        in_force = f", in force from {new.published}" if new.published else ""
        lines.append(
            f"- New edition {_edition(new)}{in_force}, was {_edition(old)}: "
            f"{link(new.url)}"
        )
    elif old.url != new.url:
        lines.append(f"- New address: {link(new.url)}")
    if new.published is None and _dates(new) - _dates(old):
        lines.append(
            "- Dates to replace: the source does not say when a change took effect, so "
            "a refresh gives the day on which it first read the change. Replace that "
            f"day in `{new.id}.yaml` with the one on an official page"
        )
    lines += _group_changes(old, new, packs, today)
    if old.read != new.read:
        lines.append(f"- Read on {new.read}. Next check due on {new.check_after}")
    return lines


def _edition(snapshot: ListSnapshot) -> str:
    return code_span(snapshot.edition) if snapshot.edition else "without a name"


def _dates(snapshot: ListSnapshot) -> set[tuple[str, str, date, str]]:
    """Return the dates on which members of each group joined and left."""
    return {
        (group.id, key, day, word)
        for group in snapshot.groups
        for key, periods in _periods(group).items()
        for day, word in _events(periods)
        if day
    }


def _group_changes(
    old: ListSnapshot, new: ListSnapshot, packs: Packs, today: date
) -> Iterator[str]:
    before = {group.id: group for group in old.groups}
    after = {group.id: group for group in new.groups}
    moved: set[tuple[str, str]] = set()
    if new.partition:
        origins = _holders(old.groups, today)
        for key, group in _holders(new.groups, today).items():
            origin = origins.get(key)
            if origin is not None and origin.id != group.id:
                moved |= {(origin.id, key), (group.id, key)}
                member = held_on(group, today)[key]
                yield (
                    f"- {code_span(packs.name(member))} moved from "
                    f"{code_span(origin.name)} to {code_span(group.name)}, "
                    f"{_since(member.valid_from)}"
                )

    for group_id, group in after.items():
        previous = before.get(group_id)
        if previous is None:
            yield f"- New group {code_span(group.name)} ({len(held_on(group, today))})"
            continue
        if previous.name != group.name:
            yield f"- {code_span(previous.name)} is now called {code_span(group.name)}"
        skip = {key for moved_id, key in moved if moved_id == group_id}
        yield from _member_changes(previous, group, packs, today, moved=skip)
    for group_id, group in before.items():
        if group_id not in after:
            yield f"- Group {code_span(group.name)} removed"


def _member_changes(
    old: GroupSnapshot,
    new: GroupSnapshot,
    packs: Packs,
    today: date,
    *,
    moved: Collection[str],
) -> Iterator[str]:
    """Report every period that differs, once.

    Members that joined, left, or will do so are listed by date. Any other
    difference gives the periods of the member before and after.
    """
    title = code_span(new.name)
    lines = {member.key: member for member in (*old.members, *new.members)}
    was, now = held_on(old, today), held_on(new, today)
    before, after = _periods(old), _periods(new)
    joined: defaultdict[date | None, list[str]] = defaultdict(list)
    left: defaultdict[date | None, list[str]] = defaultdict(list)
    revised = []
    for key, member in sorted(lines.items(), key=lambda item: packs.name(item[1])):
        gained = _events(after[key]) - _events(before[key])
        lost = _events(before[key]) - _events(after[key])
        name = code_span(packs.name(member))
        if key in now and key not in was:
            start = now[key].valid_from
            gained.discard((start, _JOINED))
            if key not in moved:
                joined[start].append(name)
        elif key in was and key not in now:
            ends = [end for _, end in after[key] if end and end <= today]
            end = max(ends, default=None)
            gained.discard((end, _LEFT))
            if key not in moved:
                left[end].append(name)
            if not after[key]:
                continue
        if not gained and not lost:
            continue
        day, word = next(iter(gained), (None, ""))
        if len(gained) == 1 and not lost and day and day > today:
            (joined if word == _JOINED else left)[day].append(name)
        else:
            revised.append(
                f"- {title}: periods of {name} were {_spans(before[key])}, and are "
                f"now {_spans(after[key])}"
            )
    for word, by_date in (("added", joined), ("removed", left)):
        for day, names in sorted(by_date.items(), key=lambda item: item[0] or date.min):
            verb = f"to be {word}" if day and day > today else word
            yield f"- {title}: {verb} {', '.join(names)}, {_since(day)}"
    yield from revised


type _Period = tuple[date | None, date | None]


def _periods(group: GroupSnapshot) -> defaultdict[str, set[_Period]]:
    periods: defaultdict[str, set[_Period]] = defaultdict(set)
    for member in group.members:
        periods[member.key].add((member.valid_from, member.valid_until))
    return periods


def _events(periods: Collection[_Period]) -> set[tuple[date | None, str]]:
    """Return the dates on which a member joined and left."""
    return {(start, _JOINED) for start, _ in periods} | {
        (end, _LEFT) for _, end in periods if end
    }


def _since(day: date | None) -> str:
    return f"from {day}" if day else "for every date"


def _spans(periods: Collection[_Period]) -> str:
    """Write periods as text, the earliest first."""
    return (
        " and ".join(
            f"{start or 'the start'} to {end or 'now'}"
            for start, end in sorted(periods, key=lambda one: one[0] or date.min)
        )
        or "none"
    )


def _holders(groups: Sequence[GroupSnapshot], day: date) -> Mapping[str, GroupSnapshot]:
    return {key: group for group in groups for key in held_on(group, day)}
