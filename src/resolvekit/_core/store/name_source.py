"""Where the names of a store come from."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class PackNames:
    """A pack, and the index of its names if one came with it.

    Attributes:
        module_id: The ID of the module.
        digest: The SHA-256 of its database.
        index: The file of the index or its content, or None without one.
    """

    module_id: str
    digest: str
    index: Path | bytes | None


@dataclass(frozen=True, slots=True)
class NameSource:
    """The packs of a store, for the index of its names.

    Attributes:
        domain: The domain of the packs.
        key: A digest of what the store holds.
        packs: The packs in the order in which the store read them.
        cache_dir: Where to keep an index that had to be built, or None to keep none.
    """

    domain: str
    key: str
    packs: tuple[PackNames, ...]
    cache_dir: Path | None
