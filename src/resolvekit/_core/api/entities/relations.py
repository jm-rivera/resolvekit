"""Outgoing relations and dangling edge diagnostics."""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._core.api.entities.ownership import owner_pack

if TYPE_CHECKING:
    from datetime import date

    from resolvekit._core.engine.interfaces import ResolverBackend
    from resolvekit._core.model import EntityRecord


def related_entities(
    entity: EntityRecord,
    *,
    runner: ResolverBackend,
    relation: str | None,
    as_of: date | None,
) -> list[EntityRecord]:
    """Hydrate outgoing targets, keeping the first occurrence of each entity.

    A target is read from the entity's own pack first.
    """
    pack_id = owner_pack(entity, runner=runner)
    own_store = runner.store_for_domain(pack_id) if pack_id is not None else None
    effective_as_of = as_of.isoformat() if as_of is not None else None
    seen: set[str] = set()
    result: list[EntityRecord] = []
    for rel in entity.relations:
        if relation is not None and rel.relation_type != relation:
            continue
        if effective_as_of is not None:
            # Half-open interval: [valid_from, valid_until)
            if rel.valid_from is not None and effective_as_of < rel.valid_from:
                continue
            if rel.valid_until is not None and effective_as_of >= rel.valid_until:
                continue
        target = own_store.get_entity(rel.target_id) if own_store is not None else None
        if target is None:
            target = runner.get_entity(rel.target_id)
        if target is None or target.entity_id in seen:
            continue
        seen.add(target.entity_id)
        result.append(target)
    return result


def unresolved_relations(
    entity: EntityRecord, *, runner: ResolverBackend, relation: str | None
) -> list[dict[str, object]]:
    """Collect dangling edges in source order without a date filter."""
    result: list[dict[str, object]] = []
    for rel in entity.relations:
        if relation is not None and rel.relation_type != relation:
            continue
        if runner.get_entity(rel.target_id) is None:
            result.append(
                {
                    "relation_type": rel.relation_type,
                    "target_id": rel.target_id,
                    "valid_from": rel.valid_from,
                    "valid_until": rel.valid_until,
                }
            )
    return result
