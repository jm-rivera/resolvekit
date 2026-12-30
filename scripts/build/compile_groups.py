"""Compile the group snapshots into the file that ships and the reference page.

Reads ``src/resolvekit/builder/data/groups/`` and writes
``src/resolvekit/_data/groups/groups.json`` and ``docs/reference/country-groups.md``.
It also writes each list file again in the form that the refresh uses, with members in
order. A file that breaks a rule is reported on one line, and nothing is written.

With ``--check`` it writes nothing, and exits with 1 when a file is not what this
command would write.

Run via::

    uv run python -m scripts.build.compile_groups
    uv run python -m scripts.build.compile_groups --check
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from resolvekit.builder.group_snapshots import (
    CATALOGUE_PATH,
    PAGE_PATH,
    SNAPSHOTS_DIR,
    catalogue_is_current,
    compile_catalogue,
    compile_page,
    unformatted_lists,
    write_list,
)
from resolvekit.builder.source_files import SourceFileError

_COMMAND = "uv run python -m scripts.build.compile_groups"


def main(
    argv: list[str] | None = None,
    *,
    directory: Path = SNAPSHOTS_DIR,
    catalogue: Path = CATALOGUE_PATH,
    page: Path = PAGE_PATH,
) -> int:
    parser = argparse.ArgumentParser(description="Compile the group snapshots.")
    parser.add_argument(
        "--check", action="store_true", help="compare with the written files only"
    )
    args = parser.parse_args(argv)
    try:
        unformatted = unformatted_lists(directory)
        if args.check:
            stale = [f"{one.id}.yaml is not in the standard form" for one in unformatted]
            if not catalogue_is_current(catalogue, page=page, directory=directory):
                stale.append(f"{catalogue} or {page} differs from the list files")
            if stale:
                print(*stale, f"Run `{_COMMAND}`", sep="\n", file=sys.stderr)
            return 1 if stale else 0
        written = {
            catalogue: compile_catalogue(directory),
            page: compile_page(directory),
        }
    except SourceFileError as error:
        print(error, file=sys.stderr)
        return 1
    for snapshot in unformatted:
        print(f"Wrote {write_list(snapshot, directory)} in the standard form")
    for path, payload in written.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        print(f"Wrote {len(payload):,} bytes to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
