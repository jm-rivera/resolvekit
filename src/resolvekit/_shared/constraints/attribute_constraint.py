"""Shared filter on the attributes stored with an entity."""

from collections.abc import Mapping
from typing import override

from resolvekit._core.engine import Constraint
from resolvekit._core.model import ResolutionContext
from resolvekit._core.model.query import AttributeValue
from resolvekit._core.store import EntityStore

type _Comparable = tuple[bool, str | int | float]


class AttributeConstraint(Constraint):
    """Keep the entities whose stored attributes have the values asked for.

    An entity passes when each attribute in ``context.attributes`` equals the value
    given, or one of them if there are several. An entity without the attribute does
    not pass. Text is compared as written, and ``True`` is no ``1``.
    """

    context_keys = frozenset({"attributes"})

    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    def is_active(self, context: ResolutionContext) -> bool:
        return bool(context.attributes)

    def keep(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> set[str]:
        wanted = _wanted(context)
        return {
            entity_id
            for entity_id, stored in store._attributes_by_id(entity_ids)
            if _missing(wanted, stored) is None
        }

    @override
    def why_excluded(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> str | None:
        wanted = _wanted(context)
        without = None
        for entity_id, stored in sorted(
            store._attributes_by_id(entity_ids), key=lambda pair: pair[0]
        ):
            failed = _missing(wanted, stored)
            if failed is None:
                continue
            if failed in stored:
                return f"{entity_id} has the value {stored[failed]!r} for {failed!r}."
            without = without or f"{entity_id} has no value for {failed!r}."
        return without


def _wanted(context: ResolutionContext) -> dict[str, set[_Comparable]]:
    """Return the accepted values of each attribute in the context."""
    return {
        name: {
            _comparable(value)
            for value in (values if isinstance(values, tuple) else (values,))
        }
        for name, values in context.attributes.items()
    }


def _missing(
    wanted: Mapping[str, set[_Comparable]], stored: Mapping[str, AttributeValue]
) -> str | None:
    """Return the first wanted attribute that *stored* does not have."""
    for name, values in wanted.items():
        if name not in stored or _comparable(stored[name]) not in values:
            return name
    return None


def _comparable(value: str | int | float | bool) -> _Comparable:
    """Return a key that tells ``True`` from ``1``, which are equal in Python."""
    return isinstance(value, bool), value
