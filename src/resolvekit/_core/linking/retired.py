"""Entity IDs that resolvekit no longer ships, and the records that replaced them.

An ID is retired when its record joins another record of the same thing.
``data/retired_ids.json`` has one row for each. A row also lists the codes of the
old record in systems where the replacement has another value, since a record holds
one code in each system.

The table does not apply to an ID that a loaded pack still holds, so an entity of
the user's own with a retired ID is still found. ``RetiredRecords`` checks this.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Collection, Mapping
from functools import cache
from importlib.resources import files
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from resolvekit._core.engine.interfaces import ResolverBackend
    from resolvekit._core.store import EntityStore


class RetiredId(NamedTuple):
    """The replacement of one ID, and the codes that only the old record had.

    *module* is the one that holds the replacement, if it has to be downloaded.
    """

    replacement: str
    codes: Mapping[str, str]
    module: str | None = None


@cache
def retired_ids() -> dict[str, RetiredId]:
    """Return the shipped table, by retired ID."""
    path = files("resolvekit._core.linking").joinpath("data/retired_ids.json")
    return {
        entity_id: RetiredId(
            row["replacement"], row.get("codes", {}), row.get("module")
        )
        for entity_id, row in json.loads(path.read_bytes()).items()
    }


def replacement_of(entity_id: str) -> str | None:
    """Return the ID that replaced *entity_id*, or None if it is not retired."""
    row = retired_ids().get(entity_id)
    return None if row is None else row.replacement


@cache
def _retired_by_code() -> dict[tuple[str, str], str]:
    return {
        (system, value.casefold()): entity_id
        for entity_id, row in retired_ids().items()
        for system, value in row.codes.items()
    }


@cache
def _retired_by_replacement() -> dict[str, list[str]]:
    former = defaultdict(list)
    for entity_id, row in retired_ids().items():
        former[row.replacement].append(entity_id)
    return dict(former)


class RetiredRecords:
    """The retired records that none of a resolver's packs holds."""

    def __init__(self, stores: Collection[EntityStore]) -> None:
        self._stores = stores

    def _is_held(self, entity_id: str) -> bool:
        return any(store.entity_types_by_id({entity_id}) for store in self._stores)

    def replacement_of(self, entity_id: str) -> str | None:
        """Return the ID that replaced *entity_id*, or None if it still stands."""
        replacement = replacement_of(entity_id)
        if replacement is None or self._is_held(entity_id):
            return None
        return replacement

    def replacement_for_code(self, system: str, value_norm: str) -> str | None:
        """Return the ID that replaced the owner of a code, or None."""
        entity_id = _retired_by_code().get((system, value_norm.casefold()))
        return None if entity_id is None else self.replacement_of(entity_id)

    def former_ids(self, entity_id: str) -> list[str]:
        """Return the retired IDs that *entity_id* replaced.

        The user's own data can still link to them.
        """
        former = _retired_by_replacement().get(entity_id, ())
        return [old_id for old_id in former if not self._is_held(old_id)]


def retired_records(runner: ResolverBackend) -> RetiredRecords:
    """Return the retired records that no pack of *runner* holds."""
    return RetiredRecords(
        [runner.store_for_domain(pack_id) for pack_id in runner.available_packs]
    )
