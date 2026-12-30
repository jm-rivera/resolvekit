"""Relations that tie one entity record to another record for a lookup.

``shares_code:<system>`` marks a code that belongs to another record. The
Asian Development Bank is an organization record and a UN statistics record, and
both carry OECD provider code 915. The organization record points to the
statistics record with ``shares_code:oecd:provider``. A lookup that finds both
returns the target, so the code still names one entity.

``succeeded_by`` points from a closed organization to the one that took over.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit._core.model import EntityRecord
    from resolvekit._core.store import EntityStore

SHARES_CODE_PREFIX = "shares_code:"
SUCCEEDED_BY = "succeeded_by"


def shares_code_relation(system: str) -> str:
    """Return the relation type that marks a shared code in *system*."""
    return f"{SHARES_CODE_PREFIX}{system}"


def shared_code_owners(entity: EntityRecord | None, system: str) -> frozenset[str]:
    """Return the other records that *entity*'s code in *system* belongs to.

    An OECD channel points to the organization and to the UN statistics record
    behind it, since either may be loaded without the other.
    """
    if entity is None:
        return frozenset()
    relation_type = shares_code_relation(system)
    return frozenset(
        r.target_id for r in entity.relations if r.relation_type == relation_type
    )


def drop_shared_codes(
    system: str, entity_ids: Iterable[str], entities: Mapping[str, EntityRecord]
) -> list[str]:
    """Drop records whose code belongs to another of the matched records.

    Records that point at each other all stay, since none of them is the owner.
    """
    matched = list(entity_ids)
    kept = [
        entity_id
        for entity_id in matched
        if shared_code_owners(entities.get(entity_id), system).isdisjoint(matched)
    ]
    return kept or matched


def follow_successors(
    entity_ids: Iterable[str], *, store: EntityStore, as_of: date | None
) -> list[str]:
    """Replace each record that had closed by *as_of* with its successor.

    Without a date nothing changes. A closed record stays when no successor is
    recorded or loaded, and the temporal constraint drops it later.
    """
    matched = list(entity_ids)
    if as_of is None:
        return matched
    return list(
        dict.fromkeys(_in_force(entity_id, store, as_of) for entity_id in matched)
    )


def _in_force(entity_id: str, store: EntityStore, as_of: date) -> str:
    visited: set[str] = set()
    while entity_id not in visited:
        visited.add(entity_id)
        entity = store.get_entity(entity_id)
        if entity is None or entity.valid_until is None or as_of < entity.valid_until:
            break
        successor = next(
            (r.target_id for r in entity.relations if r.relation_type == SUCCEEDED_BY),
            None,
        )
        if successor is None or store.get_entity(successor) is None:
            break
        entity_id = successor
    return entity_id
