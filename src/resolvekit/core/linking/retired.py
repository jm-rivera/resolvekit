"""Entity IDs that resolvekit no longer ships, and the records that replaced them.

An ID is retired when its record joins another record of the same thing.
``data/retired_ids.json`` has one row for each. A row also lists the codes of the
old record in systems where the replacement has another value, since a record holds
one code in each system.

The table applies after a lookup finds nothing, so an entity of the user's own with
a retired ID is still found.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
from typing import NamedTuple


class RetiredId(NamedTuple):
    """The replacement of one ID, and the codes that only the old record had."""

    replacement: str
    codes: Mapping[str, str]


@cache
def retired_ids() -> dict[str, RetiredId]:
    """Return the shipped table, by retired ID."""
    path = files("resolvekit.core.linking").joinpath("data/retired_ids.json")
    return {
        entity_id: RetiredId(row["replacement"], row.get("codes", {}))
        for entity_id, row in json.loads(path.read_bytes()).items()
    }


def replacement_of(entity_id: str) -> str | None:
    """Return the ID that replaced *entity_id*, or None if it is not retired."""
    row = retired_ids().get(entity_id)
    return None if row is None else row.replacement


@cache
def _replacements_by_code() -> dict[tuple[str, str], str]:
    return {
        (system, value.casefold()): row.replacement
        for row in retired_ids().values()
        for system, value in row.codes.items()
    }


def replacement_for_code(system: str, value_norm: str) -> str | None:
    """Return the ID of the record that replaced the owner of a code."""
    return _replacements_by_code().get((system, value_norm.casefold()))
