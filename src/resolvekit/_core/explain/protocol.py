"""Explainer structural protocol.

Any object with these methods satisfies ``Explainer``, including ``Resolver``,
so callers need not import the concrete facade.
"""

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from resolvekit._core.explain.result_types import ExplainedResolution

if TYPE_CHECKING:
    from resolvekit._core.explain.scorecard import Verbosity
    from resolvekit._core.model.capability_answers import RowAnswers
    from resolvekit._core.model.entity import EntityRecord
    from resolvekit._core.model.query import ResolutionContext


@runtime_checkable
class Explainer(Protocol):
    """Structural protocol satisfied by any object that can explain a resolution.

    A result also reads its entity through it when the caller asked for none.

    ``Resolver`` conforms without declaring it. ``ResolutionResult._explainer``
    is typed ``weakref.ref[Explainer]``, so the model layer does not import the
    facade.
    """

    def _resolve_explained(
        self,
        text: str,
        *,
        domain: "str | list[str] | None" = ...,
        context: "ResolutionContext | None" = ...,
        verbosity: "Verbosity | str" = ...,
        timeout: float | None = ...,
        capability_answers: "RowAnswers | None" = ...,
    ) -> ExplainedResolution: ...

    def _read_entity(
        self, pack_id: str | None, entity_id: str
    ) -> "EntityRecord | None": ...
