"""Count how names are spelt, and list the words of place names.

``resolve()`` reads both files when it decides if an unknown word is a slip or a
name that the loaded data lacks. ``letters.json`` has each run of up to four
letters of the words in names, and the number of words with it. Levels 4 and 5 are
left out, because most of their names are villages of a few countries.
``town_words.bin`` has the keys of the words in the names of cities and of the
areas of levels 2 and 3, as sorted 32-bit numbers.

Run ``uv run python -m scripts.data_maintenance.build_word_statistics`` after a
rebuild of the large geographic packs, with their databases in
``src/resolvekit/_data/geo/``. Then run ``scripts.benchmark.compare_matching``,
because the files change which misspelt names match.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from array import array
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from resolvekit._core.matching.spelling import letter_runs
from resolvekit._core.matching.words import key_of, split_words

_SOURCE = Path(__file__).parents[2] / "src" / "resolvekit"
_PLACES = ("geo.admin2", "geo.admin3", "geo.cities")
_LARGE = (*_PLACES, "geo.admin1")
_LEFT_OUT = ("geo.admin4", "geo.admin5")


@dataclass(frozen=True, kw_only=True)
class BuildConfig:
    """Inputs and output of one build.

    Args:
        min_words: Words that must have a run of letters before it is listed.
    """

    min_words: int = 3
    packs: Path = _SOURCE / "_data"
    output: Path = _SOURCE / "_core" / "matching" / "data"


def name_words(database: Path) -> Iterator[str]:
    """Yield the words of three letters or more in the names of a pack."""
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        for (name,) in connection.execute("SELECT DISTINCT value FROM names"):
            yield from (w for w in split_words(name) if len(w) > 2 and w.isalpha())
    finally:
        connection.close()


def main(config: BuildConfig | None = None) -> int:
    """Write both files, or stop if a large pack is missing."""
    config = config or BuildConfig()
    databases = {
        ".".join(path.parent.relative_to(config.packs).parts): path
        for path in sorted(config.packs.glob("*/*/entities.sqlite"))
    }
    if missing := sorted({*_LARGE} - {*databases}):
        print(f"These packs have no database: {', '.join(missing)}", file=sys.stderr)
        return 1
    words = {
        module: {*name_words(path)}
        for module, path in databases.items()
        if module not in _LEFT_OUT
    }
    counts = Counter(
        run
        for word in sorted(set().union(*words.values()))
        for letter in letter_runs(word)
        for run in letter
    )
    runs = {run: n for run, n in sorted(counts.items()) if n >= config.min_words}
    places = set().union(*(words[module] for module in _PLACES))
    keys = array("I", sorted({key_of("word", word) >> 32 for word in places}))
    if sys.byteorder != "little":
        keys.byteswap()
    (config.output / "letters.json").write_text(
        json.dumps(runs, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    (config.output / "town_words.bin").write_bytes(keys.tobytes())
    print(f"{len(runs)} runs of letters, {len(keys)} words of place names")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
