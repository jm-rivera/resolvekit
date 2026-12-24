"""The summary of a refresh, in Markdown that can serve as a pull request body."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

from resolvekit.builder.group_snapshots import GroupSnapshot, ListSnapshot
from scripts.data_maintenance.refresh_groups.packs import Packs
from scripts.data_maintenance.refresh_groups.update import held_on


@dataclass(slots=True)
class Outcome:
    """What a refresh did.

    Attributes:
        changes: The old and new version of each list that changed. The old version
            of a new list is None.
        failures: Why a list was not refreshed, by the IDs of the lists.
        checked: Number of lists that were read.
    """

    changes: list[tuple[ListSnapshot | None, ListSnapshot]] = field(
        default_factory=list
    )
    failures: dict[str, str] = field(default_factory=dict)
    checked: int = 0


def summarize(outcome: Outcome, packs: Packs, *, today: date) -> str:
    """Return the summary of a refresh by list and group."""
    lines = [
        "# Group lists",
        "",
        f"Read {outcome.checked} lists. {len(outcome.changes)} changed.",
    ]
    if outcome.failures:
        lines += ["", "## Not refreshed", ""]
        lines += [f"- {lists}: {why}" for lists, why in outcome.failures.items()]
    for old, new in outcome.changes:
        lines += ["", f"## {new.publisher}: {new.name} (`{new.id}`)", ""]
        if old is None:
            lines += [f"New list, edition {new.edition}, from <{new.url}>.", ""]
            lines += [
                f"- {group.name} ({len(held_on(group, today))})" for group in new.groups
            ]
        else:
            lines += _changes(old, new, packs, today) or [
                "- Only names or notes changed"
            ]
    return "\n".join(lines) + "\n"


def _changes(
    old: ListSnapshot, new: ListSnapshot, packs: Packs, today: date
) -> list[str]:
    lines = []
    if old.edition != new.edition:
        lines.append(f"- New edition {new.edition}, was {old.edition}: <{new.url}>")
    elif old.url != new.url:
        lines.append(f"- Edition {new.edition} was issued again: <{new.url}>")
    lines += _group_changes(old, new, packs, today)
    if old.read != new.read:
        lines.append(f"- Read on {new.read}. Next check due on {new.check_after}")
    return lines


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
                name = packs.name(held_on(group, today)[key])
                yield f"- {name} moved from {origin.name} to {group.name}"

    for group_id, group in after.items():
        previous = before.get(group_id)
        now = held_on(group, today)
        if previous is None:
            yield f"- New group {group.name} ({len(now)})"
            continue
        was = held_on(previous, today)
        if previous.name != group.name:
            yield f"- {previous.name} is now called {group.name}"
        for word, members, others in (("added", now, was), ("removed", was, now)):
            names = sorted(
                packs.name(member)
                for key, member in members.items()
                if key not in others and (group_id, key) not in moved
            )
            if names:
                yield f"- {group.name}: {word} {', '.join(names)}"
        if past := _past_changes(previous, group, today):
            yield f"- {group.name}: {past} past periods changed"
    for group_id, group in before.items():
        if group_id not in after:
            yield f"- Group {group.name} removed"


def _holders(groups: Sequence[GroupSnapshot], day: date) -> Mapping[str, GroupSnapshot]:
    return {key: group for group in groups for key in held_on(group, day)}


def _past_changes(old: GroupSnapshot, new: GroupSnapshot, today: date) -> int:
    """Count the ended periods that are new or different.

    Lines of members that left with this edition are reported as removed.
    """
    left = held_on(old, today).keys()

    def ended(group: GroupSnapshot) -> set[tuple[str, date | None, date]]:
        return {
            (member.key, member.valid_from, member.valid_until)
            for member in group.members
            if member.valid_until and member.valid_until <= today
        }

    return len({line for line in ended(new) ^ ended(old) if line[0] not in left})
