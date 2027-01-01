"""Temporal validity constraint for custom entities."""

from typing import override

from resolvekit._core.store import EntityStore
from resolvekit._shared.constraints import TemporalConstraint


class CustomTemporalConstraint(TemporalConstraint):
    """Drop the records that are not valid on ``context.as_of``.

    Records have dates only if their owner gave them, so data without any does not
    accept ``as_of``.
    """

    @override
    def applies_to(self, store: EntityStore) -> bool:
        return any(store._validity_periods())
