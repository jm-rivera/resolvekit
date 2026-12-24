"""Refresh the country group lists from the official sources.

Reads each source, rewrites the snapshots in ``src/resolvekit/builder/data/groups/``
that changed, compiles ``groups.json`` and ``docs/reference/country-groups.md``,
and prints a summary in Markdown. A source
that fails is reported and does not stop the others.

Lists of organizations, such as the EU, are kept by hand. The command compares their
members with Wikidata or an official file, and prints the ones that differ for a
person to check. ``--list`` leaves the comparison out.

The exit code is 1 when a list was not refreshed, or when a list kept by hand differs
or could not be compared.

A list that would lose a group, more than a tenth of a group's members, or part of
its history, or go back to an older edition, is refused unless ``--allow-losses`` is
given.

Run via::

    uv run python -m scripts.data_maintenance.refresh_groups
    uv run python -m scripts.data_maintenance.refresh_groups --list UN.LDC
    uv run python -m scripts.data_maintenance.refresh_groups --check

``--check`` reads no network. It prints the lists whose ``check_after`` has come and
exits with 1 if there are any.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Collection, Mapping, Sequence
from datetime import date
from functools import cache
from pathlib import Path

from resolvekit.builder.group_snapshots import (
    CATALOGUE_PATH,
    PAGE_PATH,
    SNAPSHOTS_DIR,
    ListSnapshot,
    compile_lists,
    load_lists,
    load_publishers,
    overdue_lists,
    read_matchable_names,
    read_pack_index,
    render_page,
    write_list,
)
from scripts.data_maintenance.refresh_groups.hand_kept import (
    Comparison,
    compare_hand_kept,
    describe,
)
from scripts.data_maintenance.refresh_groups.packs import Packs, read_packs
from scripts.data_maintenance.refresh_groups.report import Outcome, summarize
from scripts.data_maintenance.refresh_groups.source import Fetch, Source, fetch_url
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
        directory: Folder of the snapshots.
        catalogue: The compiled file.
        page: The reference page.
    """
    fetch = cache(fetch)
    publishers = load_publishers(directory)
    index = read_pack_index()
    names = read_matchable_names()
    lists = {snapshot.id: snapshot for snapshot in load_lists(directory)}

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
            outcome.failures[label] = f"{type(error).__name__}: {error}"
            continue

        for list_id in wanted:
            old, new = lists.get(list_id), read[list_id]
            outcome.checked += 1
            if old is not None:
                reasons = losses(old, new, today=today)
                if reasons and not allow_losses:
                    outcome.failures[list_id] = f"refused: {'; '.join(reasons)}"
                    continue
                new = next_snapshot(old, new, today=today)
                if new is old:
                    continue
            try:
                compiled({**lists, list_id: new})
            except ValueError as error:
                outcome.failures[list_id] = str(error)
                continue
            lists[list_id] = new
            outcome.changes.append((old, new))

    for _, new in outcome.changes:
        write_list(new, directory)
    written = {
        catalogue: compiled(lists),
        page: render_page(publishers, [lists[list_id] for list_id in sorted(lists)]),
    }
    for path, payload in written.items():
        if not path.is_file() or path.read_bytes() != payload:
            path.write_bytes(payload)
    return outcome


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
        "--check",
        action="store_true",
        help="print the lists that are due for a check, without reading the network",
    )
    args = parser.parse_args(argv)
    today = date.today()

    if args.check:
        overdue = overdue_lists(load_lists(), today=today)
        for snapshot in overdue:
            print(f"{snapshot.id}: due since {snapshot.check_after}, {snapshot.url}")
        return 1 if overdue else 0

    packs = read_packs()
    outcome = refresh(
        SOURCES,
        fetch_url,
        packs,
        today=today,
        only=args.lists,
        allow_losses=args.allow_losses,
    )
    comparison = Comparison()
    if not args.lists:
        comparison = compare_hand_kept(load_lists(), fetch_url, today=today)
    print(summarize(outcome, packs, today=today), end="")
    print("\n".join([*describe(comparison, packs), ""]), end="")
    failed = outcome.failures or comparison.failures or comparison.differences
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
