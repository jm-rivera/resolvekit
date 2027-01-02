"""Shared filter on the dates between which an entity is valid."""

from collections.abc import Iterable
from datetime import date
from typing import Final

from resolvekit._core.engine import Constraint
from resolvekit._core.model import ResolutionContext
from resolvekit._core.store import EntityStore

# For more records, reading every date is faster than reading the records.
_MOST_RECORDS: Final = 500


class TemporalConstraint(Constraint):
    """Drop the entities that are not valid on ``context.as_of``.

    An entity is valid from ``valid_from`` until the day before ``valid_until``.
    Without dates, it always is.
    """

    context_keys = frozenset({"as_of"})

    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    def is_active(self, context: ResolutionContext) -> bool:
        return context.as_of is not None

    def keep(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> set[str]:
        as_of = context.as_of
        if as_of is None:
            return entity_ids
        return entity_ids - {
            entity_id
            for entity_id, start, end in _periods(entity_ids, store)
            if (start and as_of < start) or (end and as_of >= end)
        }


def _periods(
    entity_ids: set[str], store: EntityStore
) -> Iterable[tuple[str, date | None, date | None]]:
    if len(entity_ids) > _MOST_RECORDS:
        return store._validity_periods()
    return (
        (entity_id, entity.valid_from, entity.valid_until)
        for entity_id, entity in store.bulk_get_entities(list(entity_ids)).items()
    )
