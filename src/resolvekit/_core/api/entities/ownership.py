"""Which pack holds an entity ID.

Two packs may use one ID for different entities, so an ID names one entity only
together with its pack. A relation stores a bare target ID. It means the entity
in its own pack when that pack holds the ID, and otherwise the entity in the
pack that does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from resolvekit._core.engine.multi_runner import scoped
from resolvekit._core.entity_types import has_type
from resolvekit._core.errors import AmbiguousResolutionError
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.linking.retired import retired_records
from resolvekit._core.model import CandidateSummary, ResolutionContext

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from datetime import date

    from resolvekit._core.engine.interfaces import ResolverBackend
    from resolvekit._core.model import EntityRecord


class OwnedEntity(NamedTuple):
    """An entity and the pack that holds it."""

    pack_id: str | None
    record: EntityRecord


def entity_owners(
    entity_id: str,
    *,
    runner: ResolverBackend,
    domains: frozenset[str] | None = None,
) -> tuple[list[OwnedEntity], Exception | None]:
    """Return every entity with this exact ID, and the first store error met.

    A retired ID that no pack holds stands for the entity that replaced it.
    A failing store does not hide the entity another pack holds. The caller must
    not report "not found" when an error is returned. *domains* limits the packs
    that are read.

    Raises:
        ResolverClosedError: If the resolver was closed meanwhile.
    """
    searched, context = scoped(runner, domains, ResolutionContext())
    packs = sorted(runner.available_packs)
    if not packs:
        record = runner.get_entity(entity_id)
        return ([OwnedEntity(None, record)] if record is not None else []), None

    owners: list[OwnedEntity] = []
    failure: Exception | None = None
    for pack_id in packs:
        if searched and pack_id not in searched:
            continue
        store = runner.store_for_domain(pack_id)
        try:
            record = store.get_entity(entity_id)
        except ResolverClosedError:
            raise
        except Exception as error:  # A store may raise any type, as in the runner.
            failure = failure or error
            continue
        if record is not None and has_type(
            record.entity_type, context._types_in(pack_id)
        ):
            owners.append(OwnedEntity(pack_id, record))
    if owners or failure is not None:
        return owners, failure
    replacement = retired_records(runner).replacement_of(entity_id)
    if replacement is None:
        return [], None
    return entity_owners(replacement, runner=runner, domains=domains)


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
) -> Mapping[str, Collection[str]]:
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
    if not scopes:
        return found
    incoming = {target_id: set(source_ids) for target_id, source_ids in found.items()}
    retired = retired_records(runner)
    for target_id, packs in scopes.items():
        linked = [target_id, *retired.former_ids(target_id)]
        for pack in packs:
            links = runner.store_for_domain(pack).bulk_get_reverse_relations(
                linked, relation_type, as_of=as_of
            )
            for source_ids in links.values():
                incoming.setdefault(target_id, set()).update(source_ids)
    return incoming
