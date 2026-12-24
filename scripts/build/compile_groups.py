"""Compile the group snapshots into the file that ships and the reference page.

Reads ``src/resolvekit/builder/data/groups/`` and writes
``src/resolvekit/_data/groups/groups.json`` and ``docs/reference/country-groups.md``.
With ``--check`` it writes nothing and exits with 1 when either file differs from
the snapshots.

Run via::

    uv run python -m scripts.build.compile_groups
    uv run python -m scripts.build.compile_groups --check
"""

from __future__ import annotations

import argparse
import sys

from resolvekit.builder.group_snapshots import (
    CATALOGUE_PATH,
    PAGE_PATH,
    GroupSnapshotError,
    catalogue_is_current,
    compile_catalogue,
    compile_page,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compile the group snapshots.")
    parser.add_argument(
        "--check", action="store_true", help="compare with the written files only"
    )
    args = parser.parse_args(argv)
    try:
        if args.check:
            if catalogue_is_current():
                return 0
            print(
                f"{CATALOGUE_PATH} or {PAGE_PATH} differs from the snapshots",
                file=sys.stderr,
            )
            return 1
        written = {CATALOGUE_PATH: compile_catalogue(), PAGE_PATH: compile_page()}
    except GroupSnapshotError as error:
        print(error, file=sys.stderr)
        return 1
    for path, payload in written.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        print(f"Wrote {len(payload):,} bytes to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
