"""Which pack holds an entity ID.

Two packs may use one ID for different entities, so an ID names one entity only
together with its pack. A relation stores a bare target ID. It means the entity
in its own pack when that pack holds the ID, and otherwise the entity in the
pack that does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from resolvekit.core.errors import AmbiguousResolutionError
from resolvekit.core.model import CandidateSummary

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from datetime import date

    from resolvekit.core.engine.interfaces import ResolverBackend
    from resolvekit.core.model import EntityRecord


class OwnedEntity(NamedTuple):
    """An entity and the pack that holds it."""

    pack_id: str | None
    record: EntityRecord


def entity_owners(
    entity_id: str, *, runner: ResolverBackend
) -> tuple[list[OwnedEntity], Exception | None]:
    """Return every entity with this exact ID, and the first store error met.

    A failing store does not hide the entity another pack holds. The caller must
    not report "not found" when an error is returned.
    """
    packs = sorted(runner.available_packs)
    if not packs:
        record = runner.get_entity(entity_id)
        return ([OwnedEntity(None, record)] if record is not None else []), None

    owners: list[OwnedEntity] = []
    failure: Exception | None = None
    for pack_id in packs:
        store = runner.store_for_domain(pack_id)
        try:
            record = store.get_entity(entity_id)
        except Exception as error:  # A store may raise any type, as in the runner.
            failure = failure or error
            continue
        if record is not None:
            owners.append(OwnedEntity(pack_id, record))
    return owners, failure


def ambiguous_owners_error(owners: list[OwnedEntity]) -> AmbiguousResolutionError:
    """Build the error for an exact reference that several entities own."""
    matched = ", ".join(
        f"{record.entity_id!r} in {pack_id!r}" for pack_id, record in owners
    )
    return AmbiguousResolutionError(
        candidates=[
            CandidateSummary(entity_id=record.entity_id, pack_id=pack_id)
            for pack_id, record in owners
        ],
        hint=f"matched entities: {matched}",
    )


def owner_pack(entity: EntityRecord, *, runner: ResolverBackend) -> str | None:
    """Return the pack that holds this record, or None when no pack does."""
    owners, _ = entity_owners(entity.entity_id, runner=runner)
    return next((pack_id for pack_id, record in owners if record == entity), None)


def linking_packs(
    entity_id: str, *, pack_id: str | None, runner: ResolverBackend
) -> frozenset[str] | None:
    """Return the packs whose relations to *entity_id* mean the one in *pack_id*.

    None means every pack, because no other pack holds the ID.
    """
    if pack_id is None:
        return None
    owners, _ = entity_owners(entity_id, runner=runner)
    others = {owner.pack_id for owner in owners} - {pack_id}
    return runner.available_packs - others if others else None


def incoming_by_target(
    target_ids: Collection[str],
    *,
    target_packs: Mapping[str, str | None],
    relation_type: str,
    as_of: date,
    runner: ResolverBackend,
) -> dict[str, set[str]]:
    """Return the IDs of entities related to each target. Targets without any are absent.

    Args:
        target_ids: Targets to read the relations of.
        target_packs: Packs that hold some of the targets. Relations to an entity
            that has the same ID in another pack are left out.
        relation_type: Relation type to read.
        as_of: Date on which a relation must be active.
        runner: Backend to read from.
    """
    scopes = {
        target_id: packs
        for target_id, pack_id in target_packs.items()
        if (packs := linking_packs(target_id, pack_id=pack_id, runner=runner))
        is not None
    }
    found = runner.bulk_get_reverse_relations(
        entity_ids=[target_id for target_id in target_ids if target_id not in scopes],
        relation_type=relation_type,
        as_of=as_of,
    )
    incoming = {target_id: set(source_ids) for target_id, source_ids in found.items()}
    for target_id, packs in scopes.items():
        for pack in packs:
            source_ids = runner.store_for_domain(pack).get_reverse_relations(
                target_id, relation_type, as_of=as_of
            )
            if source_ids:
                incoming.setdefault(target_id, set()).update(source_ids)
    return incoming


def incoming_relations(
    entity_id: str,
    *,
    pack_id: str | None,
    relation_type: str,
    as_of: date,
    runner: ResolverBackend,
) -> list[str]:
    """Return the IDs of entities related to the one *pack_id* holds."""
    packs = linking_packs(entity_id, pack_id=pack_id, runner=runner)
    if packs is None:
        return runner.get_reverse_relations(
            entity_id=entity_id, relation_type=relation_type, as_of=as_of
        )
    return sorted(
        {
            source_id
            for pack in packs
            for source_id in runner.store_for_domain(pack).get_reverse_relations(
                entity_id, relation_type, as_of=as_of
            )
        }
    )
