"""Shared filter on the attributes stored with an entity."""

from resolvekit.core.engine import Constraint
from resolvekit.core.explain import TraceSink, emit_constraint_applied
from resolvekit.core.model import (
    Candidate,
    ConstraintOutcome,
    ConstraintRole,
    Query,
    ResolutionContext,
    Severity,
)
from resolvekit.core.store import EntityStore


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

        wanted = {
            name: {
                _comparable(value)
                for value in (values if isinstance(values, tuple) else (values,))
            }
            for name, values in context.attributes.items()
        }
        entities = store.bulk_get_entities([c.entity_id for c in candidates])
        result: list[Candidate] = []
        for candidate in candidates:
            entity = entities.get(candidate.entity_id)
            stored = entity.attributes if entity is not None else {}
            failed = next(
                (
                    name
                    for name, values in wanted.items()
                    if name not in stored or _comparable(stored[name]) not in values
                ),
                None,
            )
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

        emit_constraint_applied(
            trace,
            self.name,
            filtered=len(candidates) - len(result),
            remaining=len(result),
        )
        return result


def _comparable(value: str | int | float | bool) -> tuple[bool, str | int | float]:
    """Return a key that tells ``True`` from ``1``, which are equal in Python."""
    return isinstance(value, bool), value
