"""Temporal validity constraint for custom entities."""

from typing import override

from resolvekit._core.model import ConstraintRole
from resolvekit._core.store import EntityStore
from resolvekit._shared.constraints import TemporalConstraint


class CustomTemporalConstraint(TemporalConstraint):
    """Drop the records that are not valid on ``context.as_of``.

    Records have dates only if their owner gave them, so data without any does not
    accept ``as_of``.
    """

    def __init__(self) -> None:
        super().__init__(
            name="custom_temporal_constraint",
            role=ConstraintRole.TEMPORAL_SCOPE,
        )

    @override
    def _applies_to(self, store: EntityStore) -> bool:
        return any(store._validity_periods())
