"""Turn a freshly read list into the next version of its snapshot.

What a parser sets belongs to the publisher, and replaces the snapshot. What it
leaves out, such as other names, ``defines``, ``entities`` and ``default``, stays as
written in the file. A parser that leaves out the dates of members gets them from
the difference between editions. One that gives dates replaces every line.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date

from resolvekit.builder.group_snapshots import (
    GroupSnapshot,
    ListSnapshot,
    MemberSnapshot,
    dump_list,
)

# A list may lose this share of a group's members without a person's approval.
_ACCEPTED_LOSS = 0.1


def next_snapshot(old: ListSnapshot, new: ListSnapshot, *, today: date) -> ListSnapshot:
    """Return what the snapshot should hold after reading *new*.

    An unchanged list comes back as it was, so its file keeps every byte. Once its
    ``check_after`` has come, reading it again counts as the check: ``read`` is today
    and ``check_after`` moves on, unless the parser expects an edition that is late.
    """
    merged = _merge(old, new, today=today)
    unchanged = merged.model_copy(
        update={"read": old.read, "check_after": old.check_after}
    )
    if dump_list(unchanged) != dump_list(old):
        return merged
    if old.check_after and new.check_after:
        overdue = old.check_after <= today
        if overdue and new.check_after > old.check_after:
            return merged
    return old


def held_on(group: GroupSnapshot, day: date) -> dict[str, MemberSnapshot]:
    """Return the members of a group on a date, by key."""
    return {
        member.key: member
        for member in group.members
        if (member.valid_from or date.min) <= day < (member.valid_until or date.max)
    }


def _ever_held(group: GroupSnapshot) -> dict[str, MemberSnapshot]:
    return {member.key: member for member in group.members}


def _changes(groups: Iterable[GroupSnapshot]) -> set[date]:
    """Return the dates on which a member of the groups joins or leaves."""
    return {
        day
        for group in groups
        for member in group.members
        for day in (member.valid_from, member.valid_until)
        if day
    }


def match_groups(
    old: ListSnapshot, new: ListSnapshot
) -> list[tuple[GroupSnapshot, GroupSnapshot | None]]:
    """Pair each old group with the new one that has its code, or else its ID."""
    by_code = {group.code: group for group in new.groups if group.code}
    by_id = {group.id: group for group in new.groups}
    return [
        (group, by_code.get(group.code or "") or by_id.get(group.id))
        for group in old.groups
    ]


def losses(old: ListSnapshot, new: ListSnapshot, *, today: date) -> list[str]:
    """Return the reasons not to replace *old* with *new* without a person's approval.

    Members are compared today and on each later date on which either list changes.
    If the source gives dates, they are compared on the earlier ones as well.
    """
    dated = _has_dates(new)
    reasons = []
    if _is_older(new, old):
        reasons.append(f"edition {new.edition} is older than {old.edition}")
    if _has_dates(new) and _coverage(new) > _coverage(old):
        reasons.append(f"history starts at {_coverage(new)}, not {_coverage(old)}")
    for group, successor in match_groups(old, new):
        if successor is None:
            if held_on(group, today) or _has_dates(new):
                reasons.append(f"the group {group.name} is gone")
            continue
        changes = _changes((group, successor))
        views = [
            (f" on {day}", held_on(group, day), held_on(successor, day))
            for day in (today, *sorted(changes, reverse=True))
            if dated or day >= today
        ]
        if dated:
            # The history is replaced too, so its former members count as well.
            views.append((" in its history", _ever_held(group), _ever_held(successor)))
        for when, before, after in views:
            lost = before.keys() - after.keys()
            if len(lost) > _ACCEPTED_LOSS * len(before):
                reasons.append(
                    f"{group.name} loses {len(lost)} of {len(before)} members{when}: "
                    + ", ".join(sorted(lost))
                )
                break
    if old.partition:
        gone = _placed(old, today).keys() - _placed(new, today).keys()
        if gone:
            reasons.append(f"in no group any more: {', '.join(sorted(gone))}")
    return reasons


def _placed(snapshot: ListSnapshot, day: date) -> dict[str, MemberSnapshot]:
    return {
        key: member
        for group in snapshot.groups
        for key, member in held_on(group, day).items()
    }


def _merge(old: ListSnapshot, new: ListSnapshot, *, today: date) -> ListSnapshot:
    dated = _has_dates(new)
    changed_on = new.published or today
    predecessors = {
        successor.id: group
        for group, successor in match_groups(old, new)
        if successor is not None
    }

    groups = []
    for group in new.groups:
        predecessor = predecessors.get(group.id)
        members = group.members
        if not dated:
            members = _date_changes(
                predecessor.members if predecessor else (),
                members,
                changed_on,
                start=_coverage(old),
            )
        groups.append(
            _keep_curated(predecessor, group).model_copy(update={"members": members})
        )
    if not dated:
        kept = {group.id for group in groups}
        for group in old.groups:
            if group.id not in kept:
                ended = _date_changes(group.members, (), changed_on, start=date.min)
                if ended:
                    groups.append(group.model_copy(update={"members": ended}))

    curated = {
        name: getattr(old, name)
        for name in type(old).model_fields
        if name not in new.model_fields_set
    }
    if not dated:
        published = new.published == old.published
        curated["history_from"] = old.history_from if published else _coverage(old)
    return new.model_copy(update={**curated, "groups": tuple(groups)})


def _keep_curated(old: GroupSnapshot | None, new: GroupSnapshot) -> GroupSnapshot:
    """Return the new group with the ID, and the fields its parser left out, of the old."""
    if old is None:
        return new
    curated = {
        name: getattr(old, name)
        for name in type(old).model_fields
        if name not in new.model_fields_set
    }
    if old.name.casefold() != new.name.casefold():
        # A name that found the group before still does.
        names = (*curated.get("names", new.names), old.name)
        curated["names"] = tuple(dict.fromkeys(n for n in names if n != new.name))
    return new.model_copy(update={**curated, "id": old.id})


def _date_changes(
    lines: Iterable[MemberSnapshot],
    members: Iterable[MemberSnapshot],
    changed_on: date,
    *,
    start: date,
) -> tuple[MemberSnapshot, ...]:
    """Carry the periods of a group over to an edition that gives none.

    Args:
        lines: The periods so far.
        members: The members in the new edition.
        changed_on: Date from which the new edition counts.
        start: First date the list can answer for.
    """
    present = {member.key: member for member in members}
    result = []
    # The latest period of a member comes first, so that it takes the new line.
    for line in sorted(lines, key=lambda m: m.valid_from or date.min, reverse=True):
        if line.valid_until and line.valid_until < changed_on:
            result.append(line)
        elif member := present.pop(line.key, None):
            # An end on this date was set by a reading that is now corrected.
            corrected = line.valid_until == changed_on
            result.append(
                line.model_copy(
                    update={
                        "label": member.label,
                        "code": member.code,
                        "valid_until": None if corrected else line.valid_until,
                    }
                )
            )
        elif max(line.valid_from or date.min, start) < changed_on:
            result.append(line.model_copy(update={"valid_until": changed_on}))
    joined = changed_on if changed_on > start else None
    result.extend(m.model_copy(update={"valid_from": joined}) for m in present.values())
    return tuple(result)


def _has_dates(snapshot: ListSnapshot) -> bool:
    """Whether the source gives the periods of its members."""
    return any(
        member.valid_from or member.valid_until
        for group in snapshot.groups
        for member in group.members
    )


def _coverage(snapshot: ListSnapshot) -> date:
    return snapshot.coverage_start or date.min


def _is_older(new: ListSnapshot, old: ListSnapshot) -> bool:
    if new.published and old.published:
        return new.published < old.published
    new_text, new_numbers = _version(new.edition or "")
    old_text, old_numbers = _version(old.edition or "")
    return new_text == old_text and new_numbers < old_numbers


def _version(edition: str) -> tuple[list[str], list[int]]:
    """Split an edition such as ``HCL_DACDONORS 1.6`` into its text and its numbers."""
    return re.split(r"\d+", edition), [int(n) for n in re.findall(r"\d+", edition)]
