"""Shared filter on the type of an entity."""

from collections.abc import Mapping

from resolvekit._core.engine import Constraint
from resolvekit._core.model import ResolutionContext
from resolvekit._core.store import EntityStore


class TypeConstraint(Constraint):
    """Keep the entities of the types in ``context.entity_types``."""

    context_keys = frozenset({"entity_types"})

    def __init__(
        self, name: str, *, compatibility: Mapping[str, frozenset[str]] | None = None
    ) -> None:
        """Create a type constraint.

        Args:
            name: Unique name for this constraint.
            compatibility: The other stored types that a requested type accepts. A
                type that is not listed accepts only itself.
        """
        self._name = name
        self._compatibility = compatibility or {}

    @property
    def name(self) -> str:
        return self._name

    def is_active(self, context: ResolutionContext) -> bool:
        return bool(context.entity_types)

    def keep(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> set[str]:
        requested = context.entity_types or frozenset()
        accepted = requested.union(
            *(self._compatibility.get(kind, ()) for kind in requested)
        )
        types = store.entity_types_by_id(entity_ids)
        return {eid for eid, kind in types.items() if kind in accepted}
