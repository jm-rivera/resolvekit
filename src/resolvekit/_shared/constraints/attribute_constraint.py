"""Shared filter on the attributes stored with an entity."""

from collections.abc import Mapping
from typing import override

from resolvekit._core.engine import Constraint
from resolvekit._core.explain import TraceSink, emit_constraint_applied
from resolvekit._core.model import (
    Candidate,
    ConstraintOutcome,
    ConstraintRole,
    Query,
    ResolutionContext,
    Severity,
)
from resolvekit._core.model.query import AttributeValue
from resolvekit._core.store import EntityStore

type _Comparable = tuple[bool, str | int | float]


class AttributeConstraint(Constraint):
    """Keep the entities whose stored attributes have the values asked for.

    Hard constraint: an entity passes when each attribute in ``context.attributes``
    equals the value given, or one of them if there are several. An entity without
    the attribute does not pass. Text is compared as written, and ``True`` is no
    ``1``.
    """

    context_keys = frozenset({"attributes"})

    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    def retrieval_scope(self, context: ResolutionContext) -> bool:
        return bool(context.attributes)

    @override
    def _admitted(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> set[str] | None:
        if type(self).apply is not AttributeConstraint.apply:
            return None
        wanted = _wanted(context)
        return {
            entity_id
            for entity_id, stored in store._attributes_by_id(entity_ids)
            if _missing(wanted, stored) is None
        }

    def apply(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        store: EntityStore,
        trace: TraceSink,
    ) -> list[Candidate]:
        if not context.attributes:
            return candidates

        wanted = _wanted(context)
        entities = store.bulk_get_entities([c.entity_id for c in candidates])
        result: list[Candidate] = []
        other_value = no_value = None  # For explain(), from the first of each kind.
        for candidate in candidates:
            entity = entities.get(candidate.entity_id)
            stored = entity.attributes if entity is not None else {}
            failed = _missing(wanted, stored)
            candidate.constraint_outcomes.append(
                ConstraintOutcome(
                    constraint_name=self.name,
                    passed=failed is None,
                    severity=Severity.HARD,
                    reason=None
                    if failed is None
                    else f"Attribute {failed} is {stored.get(failed)!r}",
                    role=ConstraintRole.ATTRIBUTE_SCOPE,
                )
            )
            if failed is None:
                result.append(candidate)
            elif failed in stored:
                other_value = other_value or (
                    f"{candidate.entity_id} has the value {stored[failed]!r} "
                    f"for {failed!r}."
                )
            else:
                no_value = no_value or (
                    f"{candidate.entity_id} has no value for {failed!r}."
                )

        emit_constraint_applied(
            trace,
            self.name,
            filtered=len(candidates) - len(result),
            remaining=len(result),
            detail=other_value or no_value,
        )
        return result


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
