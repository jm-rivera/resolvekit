"""EntityStore interface - the data access boundary.

Candidate sources MUST use EntityStore for all data access.
They must NOT run ad-hoc SQL directly. This abstraction enables:
- Swappable backends (SQLite, Postgres, search indexes)
- Overlay support via MergingCompositeStore
- Consistent caching and connection management
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from datetime import date
from typing import NamedTuple, Self

from resolvekit._core.model import EntityRecord, RelationRecord
from resolvekit._core.model.query import AttributeValue
from resolvekit._core.store.name_index import WHOLE_NAME


class SuggestEntity(NamedTuple):
    """The entity fields that suggest() ranks and displays.

    ``names`` rows have the shape yielded by ``iter_suggest_names()``. See
    ``EntityStore._suggest_entities()`` for which names are present.
    """

    entity_type: str
    canonical_name: str
    prominence: float
    names: list[tuple[str, str, str, str]]
    valid_until: str | None = None

    @classmethod
    def from_record(cls, record: EntityRecord, *, with_names: bool) -> Self:
        """Project a full record."""
        return cls(
            entity_type=record.entity_type,
            canonical_name=record.canonical_name,
            prominence=record.prominence or 0.0,
            names=[
                (n.value_norm, record.entity_id, n.kind, n.value) for n in record.names
            ]
            if with_names
            else [],
            valid_until=record.valid_until.isoformat() if record.valid_until else None,
        )


def union_unless_unknown(
    sets: Iterable[frozenset[str] | None],
) -> frozenset[str] | None:
    """Return the members of all *sets*, or None if one of them is None."""
    known: set[str] = set()
    for members in sets:
        if members is None:
            return None
        known.update(members)
    return frozenset(known)


class EntityStore(ABC):
    """Abstract interface for entity data access.

    This is the ONLY way candidate sources should access entity data.
    Implementations handle backend-specific details (SQL, search, etc.).

    All lookup methods use normalized values for consistent matching.
    """

    @abstractmethod
    def get_entity(self, entity_id: str) -> EntityRecord | None:
        """Get a single entity by ID.

        Args:
            entity_id: The entity identifier (e.g., "country/USA")

        Returns:
            EntityRecord if found, None otherwise
        """
        ...

    @abstractmethod
    def lookup_code(self, system: str, value_norm: str) -> list[str]:
        """Look up entity IDs by code.

        Args:
            system: Code system (e.g., "iso2", "wikidata")
            value_norm: Normalized code value

        Returns:
            List of matching entity IDs (may be empty)
        """
        ...

    @abstractmethod
    def lookup_name_exact(
        self, value_norm: str, name_kinds: set[str] | None = None
    ) -> list[str]:
        """Look up entity IDs by exact name match.

        Args:
            value_norm: Normalized name to match
            name_kinds: Optional filter by name kinds (e.g., {"canonical", "alias"})

        Returns:
            List of matching entity IDs
        """
        ...

    @abstractmethod
    def search_fulltext(
        self,
        query_norm: str,
        fields: set[str] | None = None,
        limit: int = 10,
    ) -> list[tuple[str, float, int]]:
        """Full-text search for entities.

        Args:
            query_norm: Normalized search query
            fields: Optional filter by fields to search
            limit: Maximum results to return

        Returns:
            List of (entity_id, raw_score, rank) tuples
        """
        ...

    def _search_fulltext_in_scope(
        self,
        query_norm: str,
        limit: int,
        retain_eligible: Callable[[list[str]], list[str]],
        *,
        deadline: float | None = None,
    ) -> tuple[list[tuple[str, float, int]], bool]:
        """Return scoped hits and whether the backend could honor the scope.

        A store without scoped search may hide fallback results behind a
        rejected leading hit. The result is therefore marked incomplete when
        scope removes any match, even below the limit.
        """
        hits = self.search_fulltext(query_norm, limit=limit)
        eligible = set(retain_eligible([entity_id for entity_id, _, _ in hits]))
        remaining = [hit for hit in hits if hit[0] in eligible]
        return remaining, len(remaining) == len(hits)

    def _search_fulltext_for_ids(
        self,
        query_norm: str,
        eligible_ids: frozenset[str],
        limit: int,
    ) -> list[tuple[str, float, int]]:
        """Find full-text matches from a bounded population of entity IDs."""
        if not eligible_ids or limit <= 0:
            return []
        size = limit
        while True:
            hits = self.search_fulltext(query_norm, limit=size)
            eligible = [hit for hit in hits if hit[0] in eligible_ids]
            if len(eligible) >= limit or len(hits) < size:
                return [
                    (eid, score, i + 1)
                    for i, (eid, score, _) in enumerate(eligible[:limit])
                ]
            size *= 2

    @abstractmethod
    def bulk_get_entities(self, entity_ids: list[str]) -> dict[str, EntityRecord]:
        """Get multiple entities by ID.

        Args:
            entity_ids: List of entity IDs to fetch

        Returns:
            Dict mapping entity_id to EntityRecord (missing IDs omitted)
        """
        ...

    # Optional methods with default implementations

    def lookup_code_any(self, value_norm: str) -> list[tuple[str, str]]:
        """Look up entity IDs across all code systems by normalized value.

        Used as a catch-all fallback when targeted system lookups miss.

        Args:
            value_norm: Normalized code value to search across all systems

        Returns:
            List of (entity_id, system) tuples (may be empty).
        """
        return []

    # User data is every row outside resolvekit's shipped (bundled or remote)
    # modules: from_records and BYOD datapacks, third-party modules and augment
    # overlays. A store that does not track where its rows came from treats
    # them all as user data.

    def lookup_user_code(self, system: str, value_norm: str) -> list[str]:
        """Like ``lookup_code``, keeping only hits whose code row is user data."""
        return self.lookup_code(system, value_norm)

    def owners_with_new_code(
        self, system: str, value_norm: str, entity_ids: Collection[str]
    ) -> set[str]:
        """Return the owners of a code that an overlay gave another one in its place.

        *entity_ids* are owners of the code, as ``lookup_code`` finds them.
        """
        return set()

    def lookup_user_name_exact(
        self, value_norm: str, name_kinds: set[str] | None = None
    ) -> list[str]:
        """Like ``lookup_name_exact``, keeping only hits whose name row is user data."""
        return self.lookup_name_exact(value_norm, name_kinds)

    def user_relations(self, relation_type: str) -> list[tuple[str, RelationRecord]]:
        """Return every relation of a type that is user data, with its entity ID.

        A store that cannot list its entities has none to give.
        """
        try:
            entity_ids = sorted(self.all_entity_ids())
        except NotImplementedError:
            return []
        records = self.bulk_get_entities(entity_ids)
        return [
            (entity_id, relation)
            for entity_id, record in records.items()
            for relation in record.relations
            if relation.relation_type == relation_type
        ]

    def get_relations(
        self, entity_id: str, relation_type: str | None = None
    ) -> list[str]:
        """Get related entity IDs.

        Default implementation returns empty list.
        Backends can override for efficient relation queries.

        Args:
            entity_id: Source entity ID
            relation_type: Optional filter by relation type

        Returns:
            List of related entity IDs
        """
        return []

    def all_entity_ids(self) -> set[str]:
        """Return all entity IDs in this store. Override for efficient implementation."""
        raise NotImplementedError("all_entity_ids not implemented for this store type")

    def entity_types_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        """Return the types of known IDs without requiring callers to read records."""
        return {
            eid: entity.entity_type
            for eid, entity in self.bulk_get_entities(list(entity_ids)).items()
        }

    def ids_with_other_type(
        self, entity_ids: set[str] | None, types: frozenset[str]
    ) -> set[str]:
        """Return those of *entity_ids* that have one of *types* in another module.

        None means every ID of the store.
        Two of resolvekit's modules can hold one place under different types. Its
        record has the type of the first.
        """
        return set()

    def _attributes_by_id(
        self, entity_ids: set[str]
    ) -> Iterable[tuple[str, Mapping[str, AttributeValue]]]:
        """Return each known ID with the attributes of its record."""
        return (
            (eid, entity.attributes)
            for eid, entity in self.bulk_get_entities(list(entity_ids)).items()
        )

    def _validity_periods(self) -> Iterable[tuple[str, date | None, date | None]]:
        """Return the first and the last date of each entity that has either."""
        return (
            (eid, entity.valid_from, entity.valid_until)
            for eid, entity in self.bulk_get_entities(
                list(self.all_entity_ids())
            ).items()
            if entity.valid_from or entity.valid_until
        )

    def canonical_names_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        """Return the canonical names of known IDs."""
        return {
            eid: entity.canonical_name
            for eid, entity in self._suggest_entities(list(entity_ids)).items()
        }

    def codes_by_id(self, entity_ids: set[str], system: str) -> dict[str, str]:
        """Return the code each entity has in *system*, as ``EntityRecord.code`` does.

        Entities without such a code are left out.
        """
        return {
            eid: code
            for eid, entity in self.bulk_get_entities(list(entity_ids)).items()
            if (code := entity.code(system)) is not None
        }

    def iter_names(
        self,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        with_name_meta: bool = False,
    ) -> Iterator[tuple[str, str]] | Iterator[tuple[str, str, str, str]]:
        """Yield name rows for every name in the store.

        The automaton-based parser builds its pattern set from this stream. One
        ``value_norm`` may yield several rows, because names collide, as for
        "Georgia" the country and a region. ``entity_type_prefixes`` lets
        the SMALL and LARGE automatons differ, so that country-only resolvers
        never read city names.

        Args:
            entity_type_prefixes: Optional set of entity-type prefixes (e.g.
                ``{"geo.country", "geo.admin1"}``) to restrict enumeration.
            with_name_meta: When ``False`` (default), yield 2-tuples
                ``(value_norm, entity_id)``. When ``True``, yield 4-tuples
                ``(value_norm, entity_id, name_kind, value)`` where
                ``value`` is the original-cased name (e.g. ``"AND"`` for
                Andorra's ISO alias). Used by the automaton builder to
                construct the code-shaped-alias side-table.

        Yields:
            ``(value_norm, entity_id)`` 2-tuples when ``with_name_meta=False``;
            ``(value_norm, entity_id, name_kind, value)`` 4-tuples when
            ``with_name_meta=True``. Order is unspecified.

        Raises:
            NotImplementedError: If the backend does not support enumeration.
        """
        raise NotImplementedError("iter_names not implemented for this store type")

    def code_systems(self) -> frozenset[str]:
        """Return the code system names known to this store.

        Default returns an empty frozenset. Backends with a codes table must
        override with an efficient ``SELECT DISTINCT`` (or equivalent) query,
        because ``to=`` and ``from_system=`` refuse a name that is not in it.
        """
        return frozenset()

    def attribute_names(self) -> frozenset[str]:
        """Return the names of the attributes that entities in this store have.

        Default returns an empty frozenset. A backend whose entities have attributes
        must override it, because ``to=`` refuses a name that no store returns here
        or in :meth:`code_systems`.
        """
        return frozenset()

    def name_languages(self) -> frozenset[str] | None:
        """Return the languages that names in this store have, or None if unknown.

        With None, the default, ``to="name:<language>"`` accepts any language.
        """
        return None

    def relation_types(self) -> frozenset[str] | None:
        """Return the distinct relation types stored, or None if unknown.

        None, the default, means that the store cannot list its relation types,
        so callers must not prune it. SQL backends return a set. An empty set
        means that the store holds no relations.
        """
        return None

    def close(self) -> None:  # noqa: B027
        """Release resources held by this store.

        Default implementation is a no-op. Backends with persistent
        connections (e.g., SQLite) should override to close them.
        Safe to call multiple times.
        """

    def search_prefix(
        self, query_norm: str, field: str, limit: int = 10
    ) -> list[tuple[str, float, int]]:
        """Prefix search (useful for acronyms).

        Default implementation returns empty list.
        Backends can override if prefix search is supported.

        Args:
            query_norm: Normalized prefix to match
            field: Field to search
            limit: Maximum results

        Returns:
            List of (entity_id, raw_score, rank) tuples
        """
        return []

    @property
    def _rows_are_fixed(self) -> bool:
        """Whether the rows cannot change while the store is open."""
        return False

    @property
    def _suggest_prefix_covers_infix(self) -> bool:
        """Whether prefix retrieval includes whole tokens throughout a name."""
        return False

    def _search_suggest_prefix(
        self,
        query_norm: str,
        entity_types: frozenset[str] | None,
        limit: int,
        *,
        deadline: float | None = None,
    ) -> list[tuple[str, float, int]]:
        """Find name prefixes within the requested types before applying the limit."""
        if entity_types is None:
            return self.search_prefix(query_norm, "name", limit)
        if not entity_types or limit <= 0:
            return []
        size = limit
        checked: set[str] = set()
        eligible: list[tuple[str, float, int]] = []
        while len(eligible) < limit:
            hits = self.search_prefix(query_norm, "name", size)
            types = self.entity_types_by_id({hit[0] for hit in hits} - checked)
            eligible.extend(
                hit
                for hit in hits
                if hit[0] not in checked
                and (kind := types.get(hit[0])) is not None
                and any(
                    kind == prefix or kind.startswith(f"{prefix}.")
                    for prefix in entity_types
                )
            )
            if len(hits) < size:
                break
            checked.update(hit[0] for hit in hits)
            size *= 2
        return eligible[:limit]

    def relation_targets(
        self, entity_ids: Collection[str], relation_type: str
    ) -> set[str] | None:
        """Return at least the targets of every link from some entities, on any date.

        None means that the backend cannot tell, as here.

        Args:
            entity_ids: Source entity IDs. The store need not hold them.
            relation_type: Relation type to filter by.
        """
        return None

    def get_relations_as_of(
        self, entity_id: str, relation_type: str, as_of: date
    ) -> list[str]:
        """Return target entity IDs for relations active on the given date.

        Default returns empty list. Override in backends that support temporal queries.
        Null bounds are treated as always-valid.

        Args:
            entity_id: Source entity ID.
            relation_type: Relation type to filter by.
            as_of: Reference date for the temporal filter.

        Returns:
            List of target entity IDs whose validity window contains ``as_of``.
        """
        return []

    def get_reverse_relations(
        self,
        target_id: str,
        relation_type: str,
        *,
        as_of: date | None = None,
    ) -> list[str]:
        """Return entity IDs that have a relation of given type pointing to target_id.

        When ``as_of`` is None, returns all such entities regardless of validity.
        Default returns empty list. Override in backends that support reverse lookups.

        Args:
            target_id: Target entity ID to look up.
            relation_type: Relation type to filter by.
            as_of: When provided, only returns relations active on that date.

        Returns:
            List of source entity IDs with the given relation to ``target_id``.
        """
        return []

    def bulk_get_reverse_relations(
        self,
        target_ids: Collection[str],
        relation_type: str,
        *,
        as_of: date | None = None,
    ) -> dict[str, list[str]]:
        """Return what ``get_reverse_relations`` returns for each target.

        Override in backends that can read many targets at once.

        Args:
            target_ids: Target entity IDs to look up.
            relation_type: Relation type to filter by.
            as_of: When provided, only returns relations active on that date.

        Returns:
            Source entity IDs by target ID. Targets without any are left out.
        """
        return {
            target_id: sources
            for target_id in target_ids
            if (
                sources := self.get_reverse_relations(
                    target_id, relation_type, as_of=as_of
                )
            )
        }

    def entity_ids_by_type(self, entity_type: str) -> set[str] | None:
        """Return at least the IDs of every entity of a type. None if unknown.

        A backend that does not override ``list_entities_by_type`` gives no entities,
        so an empty list from it means that the answer is unknown.
        """
        found = {e.entity_id for e in self.list_entities_by_type(entity_type)}
        return found or None

    def list_entities_by_type(self, entity_type: str) -> list[EntityRecord]:
        """Return all entities of the given type.

        Default returns empty list. Override in backends that support type filtering.

        Args:
            entity_type: Entity type string to filter by (e.g., "geo.organization").

        Returns:
            List of ``EntityRecord`` objects with the given type.
        """
        return []

    def _suggest_matches(
        self,
        query_norm: str,
        entity_types: frozenset[str] | None,
        limit: int,
        *,
        deadline: float | None = None,
    ) -> dict[str, SuggestEntity] | None:
        """Search and read in one step, or return ``None`` if that is not possible.

        The result holds the entities of ``_search_suggest_prefix`` with the
        names ``_suggest_entities`` returns for them, in no particular order.

        Raises:
            TimeoutError: If *deadline* passes while the words are looked up.
        """
        return None

    def _suggest_entities(
        self,
        entity_ids: list[str],
        query_norm: str | None = None,
        *,
        deadline: float | None = None,
    ) -> dict[str, SuggestEntity]:
        """Return the fields suggest() ranks on, keyed by entity ID.

        Backends override this to skip building full records.

        Args:
            entity_ids: Entities to read.
            query_norm: When given, ``names`` holds at least every name whose
                words start with this query. When omitted, it is empty.
            deadline: As in ``_suggest_matches``.
        """
        return {
            entity_id: SuggestEntity.from_record(
                record, with_names=query_norm is not None
            )
            for entity_id, record in self.bulk_get_entities(entity_ids).items()
        }

    def iter_suggest_names(
        self,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        entity_type_exclude_prefixes: frozenset[str] | None = None,
    ) -> Iterator[tuple[str, str, str, str]]:
        """Yield name rows for suggest() candidate materialization.

        Streams 4-tuples for every name in the store, optionally filtered by
        entity type prefix.  The caller memoizes the resulting list, so this
        method should not be called on every keystroke.

        Yields:
            ``(value_norm, entity_id, name_kind, value)`` where
            ``value`` is the original-cased name string.

        Args:
            entity_type_prefixes: When given, only names whose entity type
                starts with one of the prefixes are yielded.
            entity_type_exclude_prefixes: When given, names whose entity type
                starts with any of these prefixes are excluded.  Useful for
                filtering denylist tiers (e.g. ``geo.city``) from a broad
                unfiltered pool without listing every allowed type.

        Raises:
            NotImplementedError: If the backend does not support enumeration.
        """
        raise NotImplementedError(
            "iter_suggest_names not implemented for this store type"
        )

    def _iter_whole_names(self) -> Iterator[tuple[str, str, str, str]]:
        """Yield each ``WHOLE_NAME``, as ``iter_suggest_names`` does the others.

        Backends override this to skip reading the other names.
        """
        try:
            for row in self.iter_names(with_name_meta=True):
                if len(row) == 4 and row[2] == WHOLE_NAME:
                    yield row
        except NotImplementedError:
            # A custom store does not have to list its names.
            return

    def search_token_infix(
        self,
        query_norm: str,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        limit: int = 10,
    ) -> list[tuple[str, float, int]]:
        """Search for entities where ``query_norm`` appears as a name token.

        Used by the suggest engine to find token-infix matches (e.g. ``"york"``
        finding "New York").  FTS5 stores use a bare-token MATCH; non-FTS stores
        fall back to a ``LIKE %query%`` scan.

        Only whole FTS5 tokens match, not substrings inside a token.

        Args:
            query_norm: Normalized query token.
            entity_type_prefixes: Optional entity type filter.
            limit: Maximum results to return.

        Returns:
            List of ``(entity_id, raw_score, rank)`` tuples, or ``[]`` when
            the store does not support infix search.
        """
        return []
