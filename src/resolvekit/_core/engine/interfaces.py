"""The backend of a resolver, and what a domain pack gives to the engine."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import date
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Literal,
    NamedTuple,
    Protocol,
    Self,
    runtime_checkable,
)

from resolvekit._core.explain import TraceSink
from resolvekit._core.model import (
    Candidate,
    EntityRecord,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.store import EntityStore

if TYPE_CHECKING:
    from resolvekit._core.engine.loaded_groups import LoadedGroups
    from resolvekit._core.engine.suggest_rank import SuggestCandidate


@dataclass
class PipelineResult:
    """Result from pipeline execution, including candidates.

    Attributes:
        result: The resolution result
        candidates: Full candidate list with all details
        pack_id: Domain pack ID that produced this result (for multi-pack resolution)
    """

    result: ResolutionResult
    candidates: list[Candidate] | None = None
    pack_id: str | None = None

    @property
    def _pack_normalizations(self) -> tuple[tuple[str, str], ...] | None:
        return getattr(self, "_matched_pack_keys", None)

    def _set_pack_normalizations(
        self, values: tuple[tuple[str, str], ...] | None
    ) -> None:
        self._matched_pack_keys = values


_TIMEOUT_RESULT = ResolutionResult(
    status=ResolutionStatus.ERROR,
    reasons=(ReasonCode.TIMEOUT,),
)


@runtime_checkable
class ResolverBackend(Protocol):
    """Public runner contract consumed by the Resolver facade."""

    def resolve(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        """Resolve a query and return the final resolution result."""
        ...

    def resolve_detailed(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
    ) -> PipelineResult:
        """Resolve a query and return full pipeline data including candidates."""
        ...

    def close(self) -> None:
        """Release resources held by the backend."""
        ...

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        """Look up a fully hydrated entity by ID."""
        ...

    def bulk_get_entities(self, entity_ids: list[str]) -> dict[str, EntityRecord]:
        """Fetch multiple entities by ID; missing IDs are omitted from the result."""
        ...

    def entity_types_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        """Return the type of each entity. Missing and retired IDs are left out."""
        ...

    def ids_with_other_type(
        self, entity_ids: set[str], types: frozenset[str]
    ) -> set[str]:
        """Return those of *entity_ids* that have one of *types* in another module.

        Two of resolvekit's modules can hold one place under different types. Its
        record has the type of the first.
        """
        ...

    def canonical_names_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        """Return the name of each entity. Missing and retired IDs are left out."""
        ...

    def codes_by_id(self, entity_ids: set[str], system: str) -> dict[str, str]:
        """Return the code in *system* of each entity.

        Retired IDs and entities without such a code are left out.
        """
        ...

    def lookup_code(
        self,
        system: str,
        value_norm: str,
        *,
        pack_filter: frozenset[str] | None = None,
    ) -> list[str]:
        """Look up entity IDs by code system and normalized value."""
        ...

    def lookup_user_code(
        self,
        system: str,
        value_norm: str,
        *,
        pack_filter: frozenset[str] | None = None,
    ) -> list[str]:
        """Like ``lookup_code``, keeping only hits from user data.

        User data is every row outside resolvekit's shipped modules.
        """
        ...

    @property
    def available_packs(self) -> frozenset[str]:
        """Return the set of valid pack identifiers for ``domain=``."""
        ...

    @property
    def available_entity_types(self) -> frozenset[str]:
        """Return all entity types declared across loaded packs."""
        ...

    @property
    def available_code_systems(self) -> frozenset[str]:
        """Return all code systems available across loaded stores."""
        ...

    def context_keys(self, domains: frozenset[str] | None = None) -> frozenset[str]:
        """Return the fields of a context that *domains*, or any domain, can apply."""
        ...

    @property
    def available_attributes(self) -> frozenset[str]:
        """Return all attribute names in the loaded stores.

        The first read may scan every entity. Implementations keep the answer.
        """
        ...

    def get_reverse_relations(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: date | None = None,
    ) -> list[str]:
        """Return entity IDs that have a relation of relation_type pointing to entity_id."""
        ...

    def bulk_get_reverse_relations(
        self,
        *,
        entity_ids: Collection[str],
        relation_type: str,
        as_of: date | None = None,
    ) -> dict[str, list[str]]:
        """Return what ``get_reverse_relations`` returns for each entity.

        Entities without any such relation are left out.
        """
        ...

    def get_relations_as_of(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: date,
    ) -> frozenset[str]:
        """Return the set of target entity IDs for a relation as of a given date."""
        ...

    def list_entities_by_type(
        self,
        *,
        entity_type: str,
    ) -> list[EntityRecord]:
        """Return all entities with the given entity_type across loaded stores."""
        ...

    def lookup_pack_id(self) -> str | None:
        """Return the single pack ID for single-pack backends; None for multi-pack."""
        ...

    def lookup_name_exact(
        self,
        *,
        value: str,
        pack_filter: frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Return (pack_id, entity_id) pairs matching the given name exactly."""
        ...

    def lookup_code_attributed(
        self,
        *,
        system: str,
        value_norm: str,
        pack_filter: frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Return (pack_id, entity_id) pairs matching the code in the given system."""
        ...

    def normalize_code_value(
        self, system: str, value: str, *, pack_filter: frozenset[str] | None = None
    ) -> str:
        """Normalize *value* for *system* using the owning pack's code normalizer.

        Routes to the normalizer of the first in-scope pack that declares *system*
        in its ``available_code_systems``.  Falls back to
        ``BaseNormalizer().normalize_code`` when no pack owns the system.

        Args:
            system: Code system name (e.g., ``"iso3"``, ``"duns"``).
            value: Raw query value.
            pack_filter: When set, restrict the search to those pack IDs.

        Returns:
            Normalized code value ready for a single ``lookup_code`` call.
        """
        ...

    def store_for_domain(self, domain: str) -> EntityStore:
        """Return the EntityStore whose domain pack ID equals *domain*.

        Raises:
            ValueError: If no store is found for the given domain.
        """
        ...

    def suggest_prefix(
        self,
        *,
        query_norm: str,
        top_k: int,
        entity_type_prefixes: frozenset[str] | None = None,
        fuzzy: Literal["auto", "always", "never"] = "auto",
        deadline: float | None = None,
        pack_filter: frozenset[str] | None = None,
        _every: bool = False,
    ) -> list[SuggestCandidate]:
        """Return a ranked list of suggest candidates for a normalized prefix query.

        Implementations should union exact-prefix, token-infix, and (when
        permitted) fuzzy candidates, deduplicate by entity_id, and return at
        most ``top_k`` results sorted by ``suggest_rank.sort_key``.

        Args:
            query_norm: Normalized query prefix.
            top_k: Maximum number of candidates to return.
            entity_type_prefixes: When set, restrict candidates to entity types
                that start with one of these prefixes.
            fuzzy: ``"auto"`` runs fuzzy only on small sets of names, without
                the ``skip_fuzzy_types`` of a pack;
                ``"always"`` forces fuzzy regardless; ``"never"`` skips fuzzy.
            deadline: Absolute ``time.monotonic()`` deadline.  When exceeded
                before the fuzzy phase, return partial results rather than
                raising.
            pack_filter: When set, restrict to these pack IDs.
            _every: Return every candidate that was read, also after ``top_k``.

        Returns:
            Sorted ``list[SuggestCandidate]``, at most ``top_k`` entries unless
            *_every* is set.
        """
        return []

    def suggest_code(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        deadline: float | None = None,
    ) -> list[SuggestCandidate]:
        """Return the entities whose code is the text, as ``resolve()`` reads it.

        Args:
            query: The text, with the packs to search.
            context: What to search in them.
            entity_type_prefixes: When set, restrict candidates to these entity types
                and their subtypes.
            deadline: Absolute ``time.monotonic()`` deadline. When it passes, the list
                is empty.
        """
        return []

    def suggest_named(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        fuzzy: Literal["auto", "always", "never"] = "auto",
        deadline: float | None = None,
    ) -> list[SuggestCandidate]:
        """Return what the whole text names, as ``resolve()`` reads it.

        Args:
            query: The text, with the packs to search.
            context: What to search in them.
            fuzzy: Which types can be found by a misspelt name, as in
                :meth:`suggest_prefix`.
            deadline: Absolute ``time.monotonic()`` deadline. When it passes, the list
                is empty.

        Returns:
            One candidate, several if the text is ambiguous, or none, also if the text
            is only a part of a name. A misspelt name has the match class ``FUZZY``.
        """
        return []


@dataclass(frozen=True, slots=True)
class CodeQuery:
    """A text to look up among the codes of a pack.

    Attributes:
        query: The text, as the pack normalizes it.
        context: What the call asks for.
        store: The data of the pack.
        replacements: Finds the records of this pack that replaced the one with a
            code, by the code system and the code. Empty while a loaded pack still
            holds the retired record.
        say: Adds a rule that left out a code to ``explain()``.
    """

    query: Query
    context: ResolutionContext
    store: EntityStore
    replacements: Callable[[str, str], list[str]]
    say: Callable[[str], None]

    @property
    def key(self) -> str:
        """The text under which a name or code is stored."""
        return self.query.normalized.normalized


class CodeOwner(NamedTuple):
    """A record that has a text as its code."""

    entity_id: str
    system: str


class Constraint(ABC):
    """A filter of a call, such as its date or its parents.

    Attributes:
        context_keys: The fields of the context that the constraint applies. A call
            that gives a field raises an error if no constraint of the domains
            searched applies it.
    """

    context_keys: ClassVar[frozenset[str]] = frozenset()

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique name for this constraint."""
        ...

    @abstractmethod
    def is_active(self, context: ResolutionContext) -> bool:
        """Whether the constraint can exclude a record in *context*."""
        ...

    @abstractmethod
    def keep(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> set[str]:
        """Return the records that *context* accepts.

        Args:
            context: What the call asks for.
            entity_ids: A few records, or those of a whole catalogue.
            store: The data of the pack.
        """
        ...

    def why_excluded(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> str | None:
        """Return a note for ``explain()`` on the records that were not kept."""
        return None

    def applies_to(self, store: EntityStore) -> bool:
        """Whether *store* can hold records that this constraint tells apart.

        Runners ask once, when they open, and leave out a constraint that does not.
        """
        return True

    def accepts_parent(self, parent_id: str) -> bool:
        """Whether this constraint can use a parent that no loaded module describes."""
        return False


class GroupConstraint(Constraint):
    """A constraint that reads country groups.

    A pack can serve several resolvers, so its constraints hold no groups. Each
    runner asks for a copy that reads its own.
    """

    @abstractmethod
    def with_groups(self, groups: LoadedGroups) -> Self:
        """Return a copy of this constraint that reads *groups*."""
        ...
