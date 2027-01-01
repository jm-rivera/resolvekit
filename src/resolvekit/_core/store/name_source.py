"""Where the names of a store come from."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class NameSource:
    """The packs of a store, for the index of its names.

    Attributes:
        key: A digest of what the store holds.
        packs: The ID of each module in the order in which the store read them, and
            the index file that came with it, if it has one.
        cache_dir: Where to keep an index that had to be built, or None to keep none.
    """

    key: str
    packs: tuple[tuple[str, Path | None], ...]
    cache_dir: Path | None
