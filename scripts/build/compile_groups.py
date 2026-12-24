"""Compile the group snapshots into the file that ships with the package.

Reads ``src/resolvekit/builder/data/groups/`` and writes
``src/resolvekit/_data/groups/groups.json``. With ``--check`` it writes nothing and
exits with 1 when the file differs from the snapshots.

Run via::

    uv run python -m scripts.build.compile_groups
    uv run python -m scripts.build.compile_groups --check
"""

from __future__ import annotations

import argparse
import sys

from resolvekit.builder.group_snapshots import (
    CATALOGUE_PATH,
    GroupSnapshotError,
    catalogue_is_current,
    compile_catalogue,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compile the group snapshots.")
    parser.add_argument(
        "--check", action="store_true", help="compare with the shipped file only"
    )
    args = parser.parse_args(argv)
    try:
        if args.check:
            if catalogue_is_current():
                return 0
            print(f"{CATALOGUE_PATH} differs from the snapshots", file=sys.stderr)
            return 1
        payload = compile_catalogue()
    except GroupSnapshotError as error:
        print(error, file=sys.stderr)
        return 1
    CATALOGUE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CATALOGUE_PATH.write_bytes(payload)
    print(f"Wrote {len(payload):,} bytes to {CATALOGUE_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
