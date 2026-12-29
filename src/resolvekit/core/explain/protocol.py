"""Explainer structural protocol.

Any object with these methods satisfies ``Explainer``, including ``Resolver``,
so callers need not import the concrete facade.
"""

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from resolvekit.core.explain.result_types import ExplainedResolution

if TYPE_CHECKING:
    from resolvekit.core.explain.scorecard import Verbosity
    from resolvekit.core.model.entity import EntityRecord
    from resolvekit.core.model.query import ResolutionContext
    from resolvekit.core.model.result import ResolutionResult


@runtime_checkable
class Explainer(Protocol):
    """Structural protocol satisfied by any object that can explain a resolution.

    A result also reads its entity through it when the caller asked for none, and
    looks up the contexts that settle a tie.

    ``Resolver`` conforms without declaring it. ``ResolutionResult._explainer``
    is typed ``weakref.ref[Explainer]``, so the model layer does not import the
    facade.
    """

    def resolve_explained(
        self,
        text: str,
        *,
        domain: "str | list[str] | None" = ...,
        context: "ResolutionContext | None" = ...,
        verbosity: "Verbosity | str" = ...,
    ) -> ExplainedResolution: ...

    def _read_entity(
        self, pack_id: str | None, entity_id: str
    ) -> "EntityRecord | None": ...

    def _refine(self, result: "ResolutionResult") -> "dict[str, ResolutionContext]": ...
