"""Refresh the country group lists from the official sources.

Reads each source, rewrites the snapshots in ``src/resolvekit/builder/data/groups/``
that changed, compiles ``groups.json`` and ``docs/reference/country-groups.md``,
and prints a summary in Markdown. A source that fails is reported and does not stop
the others. The summary also has the lists that are due for a check.

Lists of organizations, such as the EU, are kept by hand. The command compares their
members with Wikidata or an official file, and prints the ones that differ for a
person to check. ``--list`` leaves the comparison out.

The exit code is 1 when a list was not refreshed or is due for a check, and when a
list kept by hand differs or could not be compared.

Without ``--allow-losses``, a list is refused if it would lose a group, more than a
tenth of a group's members on any date, or part of its history, or if it would go back
to an older edition. A country that is no longer in any group of the list is also a loss.
An edition that is not in force yet is refused until it is.

``--baseline`` names a folder with the lists as they were before earlier refreshes.
Losses are then counted, and the summary is written, against those lists. The monthly
workflow gives the lists on ``main``, because it can start from the branch of an open
pull request.

Run via::

    uv run python -m scripts.data_maintenance.refresh_groups
    uv run python -m scripts.data_maintenance.refresh_groups --list UN.LDC
    uv run python -m scripts.data_maintenance.refresh_groups --check
    uv run python -m scripts.data_maintenance.refresh_groups --checked ASEAN

``--check`` reads no network. It prints the lists whose ``check_after`` has come and
exits with 1 if there are any. If there are none, it prints the next date.

``--checked`` records that a person compared a list kept by hand with its publisher
today and found no change. The next check is then due in a year.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Collection, Mapping, Sequence
from datetime import date, timedelta
from functools import cache
from pathlib import Path

from resolvekit.builder.group_snapshots import (
    CATALOGUE_PATH,
    PAGE_PATH,
    SNAPSHOTS_DIR,
    GroupSnapshot,
    ListSnapshot,
    MemberSnapshot,
    compile_lists,
    dump_list,
    load_lists,
    load_publishers,
    overdue_lists,
    read_matchable_names,
    read_pack_index,
    render_page,
    write_list,
)
from scripts.build import compile_groups
from scripts.data_maintenance.refresh_groups.hand_kept import (
    Comparison,
    compare_hand_kept,
    describe,
)
from scripts.data_maintenance.refresh_groups.packs import Packs, read_packs
from scripts.data_maintenance.refresh_groups.report import (
    Outcome,
    describe_due,
    summarize,
)
from scripts.data_maintenance.refresh_groups.source import (
    Fetch,
    Source,
    SourceError,
    fetch_url,
)
from scripts.data_maintenance.refresh_groups.sources import SOURCES
from scripts.data_maintenance.refresh_groups.update import losses, next_snapshot


def refresh(
    sources: Sequence[Source],
    fetch: Fetch,
    packs: Packs,
    *,
    today: date,
    only: Collection[str] = (),
    allow_losses: bool = False,
    baseline: Path | None = None,
    directory: Path = SNAPSHOTS_DIR,
    catalogue: Path = CATALOGUE_PATH,
    page: Path = PAGE_PATH,
) -> Outcome:
    """Read the sources, and write the snapshots, catalogue and page that changed.

    Args:
        sources: The sources to read.
        fetch: Reads one address.
        packs: The records that codes refer to.
        today: Date of reading.
        only: IDs of the lists to refresh. Empty means all.
        allow_losses: Accept lists that lose groups, members or history.
        baseline: Folder of the lists that losses and changes are measured from.
            The default is the lists in ``directory`` before the run.
        directory: Folder of the snapshots.
        catalogue: The compiled file.
        page: The reference page.
    """
    fetch = cache(fetch)
    publishers = load_publishers(directory)
    index = read_pack_index()
    names = read_matchable_names()
    lists = {snapshot.id: snapshot for snapshot in load_lists(directory)}
    starting = {one.id: one for one in load_lists(baseline)} if baseline else {**lists}
    refreshed: dict[str, ListSnapshot] = {}

    def compiled(current: Mapping[str, ListSnapshot]) -> bytes:
        ordered = [current[list_id] for list_id in sorted(current)]
        return compile_lists(publishers, ordered, packs=index, matchable_names=names)

    outcome = Outcome()
    for source in sources:
        wanted = [list_id for list_id in source.lists if not only or list_id in only]
        if not wanted:
            continue
        label = ", ".join(wanted)
        try:
            read = {
                snapshot.id: snapshot
                for snapshot in source.parse(source.read(fetch), packs, today)
            }
            if set(read) != set(source.lists):
                raise ValueError(f"the source gave {sorted(read)}")
        # A source can fail in many ways, and none may stop the others.
        except Exception as error:
            outcome.failures[label] = _reason(error, source)
            continue

        for list_id in wanted:
            old, new = lists.get(list_id), read[list_id]
            outcome.checked += 1
            if new.published and new.published > today:
                outcome.failures[list_id] = (
                    f"refused: edition {new.edition} is in force from {new.published}. "
                    "Run again on or after that date."
                )
                continue
            merged = new if old is None else next_snapshot(old, new, today=today)
            if merged is old:
                outcome.scheduled += _scheduled(merged)
                continue
            before = starting.get(list_id, old)
            # The list on the branch of an open pull request can have losses that a
            # person accepted there.
            reasons = losses(before, new, today=today, accepted=old) if before else []
            if reasons and not allow_losses:
                outcome.failures[list_id] = (
                    f"refused: {'; '.join(reasons)}. If the publisher made this "
                    f"change, run again with --list {list_id} --allow-losses."
                )
                continue
            try:
                compiled({**lists, list_id: merged})
            except ValueError as error:
                outcome.failures[list_id] = str(error)
                continue
            lists[list_id] = refreshed[list_id] = merged
            outcome.scheduled += _scheduled(merged)

    for new in refreshed.values():
        write_list(new, directory)
    for list_id in (list_id for source in sources for list_id in source.lists):
        before, after = starting.get(list_id), lists.get(list_id)
        if after is None or after is before or (only and list_id not in only):
            continue
        if before is None or dump_list(before) != dump_list(after):
            outcome.changes.append((before, after))
    written = {
        catalogue: compiled(lists),
        page: render_page(publishers, [lists[list_id] for list_id in sorted(lists)]),
    }
    for path, payload in written.items():
        if not path.is_file() or path.read_bytes() != payload:
            path.write_bytes(payload)
    return outcome


def _scheduled(
    snapshot: ListSnapshot,
) -> list[tuple[ListSnapshot, GroupSnapshot, MemberSnapshot]]:
    """Return the members with an end that the source, just read, does not have yet."""
    return [
        (snapshot, group, member)
        for group in snapshot.groups
        for member in group.members
        if member.scheduled
    ]


def _reason(error: Exception, source: Source) -> str:
    """Say why a source failed, with its address."""
    if isinstance(error, SourceError):
        return str(error)
    urls = ", ".join(source.urls)
    if isinstance(error, KeyError):
        return f"{urls} does not have {error}, which the parser looks for"
    return f"{urls}: {type(error).__name__}: {error}"


def _print_check(lists: Sequence[ListSnapshot], *, today: date) -> int:
    """Print the lists that are due, or the next date, and return the exit code."""
    due = overdue_lists(lists, today=today)
    for snapshot in due:
        print(f"{snapshot.id}: due since {snapshot.check_after}, {snapshot.url}")
    if due:
        return 1
    dates = [one.check_after for one in lists if one.check_after]
    following = min(dates)
    first = ", ".join(one.id for one in lists if one.check_after == following)
    print(f"No list is due. Next: {following}, {first}")
    return 0


def mark_checked(
    list_ids: Collection[str],
    *,
    today: date,
    directory: Path = SNAPSHOTS_DIR,
    catalogue: Path = CATALOGUE_PATH,
    page: Path = PAGE_PATH,
) -> int:
    """Record that a person read the sources of lists today and found no change."""
    following = today + timedelta(days=365)
    for snapshot in load_lists(directory):
        if snapshot.id in list_ids:
            dates = {"read": today, "check_after": following}
            write_list(snapshot.model_copy(update=dates), directory)
            print(f"{snapshot.id}: next check on {following}")
    return compile_groups.main([], directory=directory, catalogue=catalogue, page=page)


def main(argv: list[str] | None = None) -> int:
    known = [list_id for source in SOURCES for list_id in source.lists]
    parser = argparse.ArgumentParser(
        description="Refresh the country group lists from the official sources."
    )
    parser.add_argument(
        "--list",
        dest="lists",
        action="append",
        choices=known,
        metavar="ID",
        default=[],
        help="refresh one list only, may be repeated: " + ", ".join(known),
    )
    parser.add_argument(
        "--allow-losses",
        action="store_true",
        help="accept lists that lose groups, members or history",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        metavar="DIR",
        help="count losses and changes from the lists in this folder",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="print the lists that are due for a check, without reading the network",
    )
    parser.add_argument(
        "--checked",
        action="append",
        metavar="ID",
        default=[],
        help="record that a list kept by hand has not changed, may be repeated",
    )
    args = parser.parse_args(argv)
    today = date.today()

    if args.checked:
        by_hand = {one.id for one in load_lists()} - set(known)
        if unknown := set(args.checked) - by_hand:
            parser.error(f"no list kept by hand: {', '.join(sorted(unknown))}")
        return mark_checked(args.checked, today=today)

    if args.check:
        return _print_check(load_lists(), today=today)

    packs = read_packs()
    outcome = refresh(
        SOURCES,
        fetch_url,
        packs,
        today=today,
        only=args.lists,
        allow_losses=args.allow_losses,
        baseline=args.baseline,
    )
    lists = load_lists()
    comparison = Comparison()
    if args.lists:
        lists = tuple(one for one in lists if one.id in args.lists)
    else:
        by_hand = [one for one in lists if one.id not in known]
        comparison = compare_hand_kept(by_hand, fetch_url, today=today)
    due = overdue_lists(lists, today=today)
    print(summarize(outcome, packs, today=today), end="")
    print("\n".join([*describe_due(due), *describe(comparison, packs), ""]), end="")
    return 1 if outcome.failures or due or comparison.needs_a_person else 0


if __name__ == "__main__":
    sys.exit(main())
