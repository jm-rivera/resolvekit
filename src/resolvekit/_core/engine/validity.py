"""Describe the records that only the date of the context keeps out of a result."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from resolvekit._core.engine.settle import GetEntity, Owner, owner_summary
from resolvekit._core.model import (
    EntityRecord,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.result import LISTED_CANDIDATES


def ruled_out_by_date(
    result: ResolutionResult,
    owners: Sequence[Owner],
    as_of: date,
    get_entity: GetEntity,
) -> ResolutionResult | None:
    """Return no match for a text that names only records not valid on *as_of*.

    Args:
        result: What matching found without them. Its candidates come after them.
        owners: The records with the text as a name or code, when no date is given.
        as_of: The date of the context.
        get_entity: Reads a record of a domain.

    Returns:
        The result with the records first, or None if one of them is valid.
    """
    notes = []
    for owner in owners:
        entity = get_entity(owner.pack_id, owner.entity_id)
        note = None if entity is None else _dates_note(entity, as_of)
        if note is None:
            return None
        notes.append(note)
    if not notes:
        return None
    named = {owner.entity_id for owner in owners}
    others = [c for c in result.candidates if c.entity_id not in named]
    removed = [owner_summary(owner, get_entity) for owner in owners]
    ruled_out = result.model_copy(
        update={
            "status": ResolutionStatus.NO_MATCH,
            "entity_id": None,
            "score": None,
            "match_tier": None,
            "is_spelling_correction": False,
            "candidates": (*removed, *others)[:LISTED_CANDIDATES],
            "reasons": (ReasonCode.FILTERED_BY_CONSTRAINT,),
        }
    )
    ruled_out._rejected_ids = result._rejected_ids | named
    ruled_out._out_of_date = tuple(notes)
    return ruled_out


def _dates_note(entity: EntityRecord, as_of: date) -> str | None:
    """Say when *entity* is valid, or return None if it is on *as_of*."""
    start, end = entity.valid_from, entity.valid_until
    if not ((start and as_of < start) or (end and as_of >= end)):
        return None
    dates = [f"from {start}"] if start else []
    dates += [f"until {end}"] if end else []
    return (
        f"{entity.canonical_name} ({entity.entity_id}) is not valid on {as_of}, "
        f"because it is valid {' '.join(dates)}."
    )
