"""Write the indexes of names that come with the package.

Reads the bundled packs and writes ``src/resolvekit/_data/names/``. Without these files
a new process builds the indexes, which takes over a second. Run it after a change to
the bundled packs, to ``knowledge.json``, or to how names are split and filed.

With ``--check`` it writes nothing, and exits with 1 when a file is not what this
command would write.

Run via::

    uv run python -m scripts.build.build_name_indexes
    uv run python -m scripts.build.build_name_indexes --check
"""

from __future__ import annotations

import argparse
import sys

from resolvekit.builder.name_files import write_shipped_indexes
from scripts.release._common import PROJECT_ROOT


def main(argv: list[str] | None = None) -> int:
    """Write or check the files, and return the exit code."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--check", action="store_true", help="only compare the files")
    check = parser.parse_args(argv).check
    changed = write_shipped_indexes(
        PROJECT_ROOT / "src" / "resolvekit" / "_data", check=check
    )
    for path in changed:
        print(f"{path.name} {'is out of date' if check else 'written'}")
    return int(check and bool(changed))


if __name__ == "__main__":
    sys.exit(main())
