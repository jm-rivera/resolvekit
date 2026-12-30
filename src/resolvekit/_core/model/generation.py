"""Generation context for candidate sources."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from resolvekit._core.model.query import _SpanContext

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from resolvekit._core.explain import TraceSink
    from resolvekit._core.model.candidate import Candidate
    from resolvekit._core.model.query import Query, ResolutionContext
    from resolvekit._core.store import EntityStore


@dataclass
class GenerationContext:
    """The arguments of ``CandidateSource.generate()``.

    Attributes:
        query: The resolution query
        context: Resolution context (hints, filters)
        store: Entity data store
        budget: Maximum candidates to return
        trace: Trace sink for events
        existing_candidates: Existing candidates (for rerankers)
        deadline: Absolute monotonic deadline for cooperative cancellation
            (``time.monotonic()`` value); ``None`` means no limit.
    """

    query: Query
    context: ResolutionContext
    store: EntityStore
    budget: int
    trace: TraceSink
    existing_candidates: list[Candidate] = field(default_factory=list)
    deadline: float | None = None

    allowed_entity_ids: frozenset[str] | None = None
    _retain_eligible: Callable[[list[str]], list[str]] | None = field(
        default=None, repr=False
    )

    _after_retirement: Callable[[str, str], list[tuple[str, str]]] | None = field(
        default=None, repr=False
    )

    incomplete: bool = field(default=False, init=False)
    _code_out_of_scope: bool = field(default=False, init=False)
    _skip_approximate: bool = field(default=False, init=False)

    def mark_incomplete(self) -> None:
        """Report that some eligible evidence could not be enumerated."""
        self.incomplete = True

    def _mark_code_out_of_scope(self) -> None:
        """Report that the query is a known code whose owners are all out of scope.

        Only exact sources run after this. Matching the letters of a code
        approximately would resolve it to an unrelated entity.
        """
        self._code_out_of_scope = True
        self._skip_approximate = True

    def _mark_name_out_of_scope(self) -> None:
        """Report that the query names an entity of this pack that is out of scope.

        Only exact sources of this pack run after this, as for a code. Other
        packs keep their matches.
        """
        self._skip_approximate = True

    @property
    def has_retrieval_scope(self) -> bool:
        """Whether fallback sources must consider a caller constraint."""
        return self._retain_eligible is not None

    def retain_eligible(self, entity_ids: Iterable[str]) -> list[str]:
        """Keep eligible owners in retrieval order, before applying a source budget."""
        allowed = self.allowed_entity_ids
        ids = [eid for eid in entity_ids if allowed is None or eid in allowed]
        return self._retain_eligible(ids) if self._retain_eligible is not None else ids

    def retain_code_owners(self, entity_ids: Iterable[str]) -> list[str]:
        """Keep the eligible owners of a code, in retrieval order.

        ``parse()`` finds text by the names and codes it looks for, and leaves out
        codes such as "AU" for Australia. A code counts for a mention only if its
        owner has the type of an entity that ``parse()`` found there.
        """
        ids = self.retain_eligible(entity_ids)
        if not ids or not isinstance(self.context, _SpanContext):
            return ids
        types = self.store.entity_types_by_id(set(ids))
        return [eid for eid in ids if types.get(eid) in self.context.detected_types]

    def limit_exact(self, entity_ids: list[str]) -> list[str]:
        """Bound eligible exact owners and report which lookups were truncated."""
        distinct = list(dict.fromkeys(entity_ids))
        if len(distinct) > self.budget:
            self.mark_incomplete()
        return distinct[: self.budget]

    def _replaced_owners(self, system: str, value_norm: str) -> list[str]:
        """Return the entity of this pack that replaced the one with a code.

        Empty while a loaded pack still holds the retired entity.
        """
        if self._after_retirement is None:
            return []
        return [eid for _, eid in self._after_retirement(system, value_norm)]

    @property
    def _detected_names(self) -> tuple[str, ...]:
        """Stored names that parse() found in the text without their accents."""
        context = self.context
        return context.detected_names if isinstance(context, _SpanContext) else ()

    @property
    def text_norm(self) -> str:
        """Normalized query text."""
        return self.query.normalized.normalized
