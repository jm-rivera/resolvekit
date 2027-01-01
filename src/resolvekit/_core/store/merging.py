"""MergingCompositeStore for overlay composition with entity merging."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
    Set,
)
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from itertools import batched
from typing import TYPE_CHECKING, TypeVar, override

from resolvekit._core.linking.exact_code import code_spellings
from resolvekit._core.merge import EntityMerger
from resolvekit._core.model import EntityRecord, RelationRecord
from resolvekit._core.store.interface import (
    EntityStore,
    SuggestEntity,
    union_unless_unknown,
)
from resolvekit._core.store.sqlite import SQLiteEntityStore

if TYPE_CHECKING:
    from resolvekit._core.linking import Normalizer


_NameRow = TypeVar("_NameRow", bound=tuple[str, ...] | tuple[str, str, str, str])
_SearchHit = tuple[str, float, int]
_TypeFilter = frozenset[str] | None
_VISIBLE_IDS_MEMO_SIZE = 16


def _visible_hits(
    page: list[_SearchHit], visible: frozenset[str] | None
) -> list[_SearchHit]:
    return [hit for hit in page if visible is None or hit[0] in visible]


def _merge_pools(
    base: list[_SearchHit], overlay: list[_SearchHit], limit: int
) -> list[_SearchHit]:
    """Merge base and overlay hits into at most ``limit`` rows, one per entity.

    Each pool holds up to ``limit`` visible hits. Entities with an overlay hit always
    survive; base hits fill the remaining slots in base order, so a base that
    alone fills ``limit`` cannot push an overlay's alias out. Base rows come
    first, and an entity hit by both keeps its base row.
    """
    overlay_hit = {hit[0] for hit in overlay}
    base_slots = limit - len(overlay_hit)
    results: list[_SearchHit] = []
    for hit in base:
        if hit[0] in overlay_hit:
            results.append(hit)
            overlay_hit.discard(hit[0])
        elif base_slots > 0:
            results.append(hit)
            base_slots -= 1
    results.extend(hit for hit in overlay if hit[0] in overlay_hit)
    return results


@dataclass(frozen=True)
class OverlayPolicy:
    """Enforcement policy for an overlay store."""

    allow_new_entities: bool = False
    preserve_canonical_name: bool = False


def visible_code_systems(
    stores: Sequence[EntityStore], policies: Sequence[OverlayPolicy | None]
) -> frozenset[str]:
    """Return systems with at least one visible owner in the catalogue."""
    bases = [
        store for store, policy in zip(stores, policies, strict=True) if policy is None
    ]
    systems: set[str] = set()
    restricted = []
    for store, policy in zip(stores, policies, strict=True):
        if policy is not None and not policy.allow_new_entities:
            restricted.append(store)
        else:
            systems.update(store.code_systems())

    for store in restricted:
        missing = store.code_systems() - systems
        if not missing:
            continue
        if isinstance(store, SQLiteEntityStore):
            for system in missing:
                with closing(store._iter_code_entity_ids(system)) as owners:
                    for group in batched(owners, 256):
                        ids = set(group)
                        if any(base.entity_types_by_id(ids) for base in bases):
                            systems.add(system)
                            break
        else:
            systems |= _visible_names(
                store, bases, missing, lambda entity: entity.codes_dict
            )
    return frozenset(systems)


def visible_attribute_names(
    stores: Sequence[EntityStore], policies: Sequence[OverlayPolicy | None]
) -> frozenset[str]:
    """Return attribute names with at least one visible owner in the catalogue."""
    layers = list(zip(stores, policies, strict=True))
    bases = [store for store, policy in layers if policy is None]
    restricted = [
        store
        for store, policy in layers
        if policy is not None and not policy.allow_new_entities
    ]
    names: set[str] = set()
    for store in stores:
        if store not in restricted:
            names |= store.attribute_names()
    for store in restricted:
        if missing := store.attribute_names() - names:
            names |= _visible_names(
                store, bases, missing, lambda entity: entity.attributes
            )
    return frozenset(names)


def _visible_names(
    store: EntityStore,
    bases: Sequence[EntityStore],
    wanted: Set[str],
    names_of: Callable[[EntityRecord], Mapping[str, object]],
) -> set[str]:
    """Return the *wanted* names on entities of *store* that a base also holds."""
    found: set[str] = set()
    for group in batched(store.all_entity_ids(), 256):
        ids = set(group)
        allowed = {
            entity_id for base in bases for entity_id in base.entity_types_by_id(ids)
        }
        for entity in store.bulk_get_entities(list(allowed)).values():
            found |= names_of(entity).keys() & wanted
        if wanted <= found:
            break
    return found


class MergingCompositeStore(EntityStore):
    """Wraps multiple stores with overlay merging.

    Merges entities from all stores in order, applying full merge semantics:
    - Scalars: Later store wins
    - Lists: Union with deduplication
    - Dicts: Deep merge, later wins on conflict

    Stores are ordered base-first, overlays after in precedence order.
    """

    def __init__(
        self,
        stores: list[EntityStore],
        normalizer: Normalizer,
        overlay_policies: list[OverlayPolicy | None] | None = None,
    ) -> None:
        """Initialize MergingCompositeStore.

        Args:
            stores: List of stores, base first, overlays in precedence order
            normalizer: Domain-specific normalizer for merge deduplication
            overlay_policies: Per-store policies; None = base store (no policy)
        """
        self._stores = list(stores)
        self._merger = EntityMerger(normalizer)
        self._overlay_policies = overlay_policies or [None] * len(self._stores)

        # Pre-compute base entity IDs for enforcement
        self._base_entity_ids: set[str] | None = None
        if any(
            p is not None and not p.allow_new_entities for p in self._overlay_policies
        ):
            base_ids: set[str] = set()
            for i, store in enumerate(self._stores):
                if self._overlay_policies[i] is None:
                    base_ids.update(store.all_entity_ids())
            self._base_entity_ids = base_ids
        # Stores are immutable while open, so the memo needs no invalidation.
        self._visible_ids_memo: dict[
            tuple[int, _TypeFilter, _TypeFilter, bool],
            tuple[frozenset[str], int] | None,
        ] = {}

    @property
    def _rows_are_fixed(self) -> bool:
        return all(store._rows_are_fixed for store in self._stores)

    def _is_restricted(self, store_index: int) -> bool:
        policy = self._overlay_policies[store_index]
        return policy is not None and not policy.allow_new_entities

    def _is_overlay_blocked(self, store_index: int, entity_id: str) -> bool:
        """Return whether an overlay entity must be filtered out."""
        if self._base_entity_ids is None:
            return False
        policy = self._overlay_policies[store_index]
        if policy is None or policy.allow_new_entities:
            return False
        return entity_id not in self._base_entity_ids

    def close(self) -> None:
        """Close all inner stores."""
        for store in self._stores:
            store.close()

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        """Get entity, merging from all stores.

        Collects entity from each store that has it, then merges
        in order (base first, overlays after). Overlay entities that
        introduce new IDs when allow_new_entities=False are filtered out.
        """
        return self._merge_entity(
            entity_id,
            ((i, store.get_entity(entity_id)) for i, store in enumerate(self._stores)),
        )

    def _merge_entity(
        self,
        entity_id: str,
        records: Iterable[tuple[int, EntityRecord | None]],
    ) -> EntityRecord | None:
        merged: EntityRecord | None = None
        for i, entity in records:
            if entity is None or self._is_overlay_blocked(i, entity_id):
                continue
            if merged is None:
                merged = entity
                continue
            policy = self._overlay_policies[i]
            merged = self._merger.merge(
                merged,
                entity,
                preserve_canonical_name=bool(policy and policy.preserve_canonical_name),
            )
        return merged

    def lookup_code(self, system: str, value_norm: str) -> list[str]:
        """Lookup by code, merging IDs from all stores.

        An entity whose code an overlay replaced is found by the old one until
        another entity has it.
        """
        return self._in_use(
            system,
            value_norm,
            lambda key: self._merge_ids_indexed(
                (i, store.lookup_code(system, key))
                for i, store in enumerate(self._stores)
            ),
        )

    @override
    def owners_with_new_code(
        self, system: str, value_norm: str, entity_ids: Collection[str]
    ) -> set[str]:
        replaced: set[str] = set()
        wanted = set(entity_ids)
        spelled = code_spellings(system, value_norm)
        for i, store in enumerate(self._stores):
            if not (visible := self._visible_in(i, wanted)):
                continue
            # Several base stores can hold codes of one entity side by side.
            if self._overlay_policies[i] is not None:
                replaced |= {
                    entity_id
                    for entity_id, code in store.codes_by_id(visible, system).items()
                    if code_spellings(system, code.casefold())[0] != spelled[0]
                }
            replaced -= set(store.lookup_code(system, value_norm))
        return replaced

    def _in_use(
        self, system: str, value_norm: str, read: Callable[[str], list[str]]
    ) -> list[str]:
        """Return the entities that have a code, or else the last one that had it.

        *read* returns the entities that have or had a spelling of the code.
        """
        owners = read(value_norm)
        spellings = code_spellings(system, value_norm)
        if not owners or (len(owners) == 1 and len(spellings) == 1):
            return owners
        replaced = self.owners_with_new_code(system, value_norm, owners)
        if current := [eid for eid in owners if eid not in replaced]:
            return current
        for spelling in spellings:
            if spelling != value_norm and (others := read(spelling)):
                replaced = self.owners_with_new_code(system, spelling, others)
                if current := [eid for eid in others if eid not in replaced]:
                    return current
        for store in reversed(self._stores):
            held = set(store.lookup_code(system, value_norm))
            if last := [eid for eid in owners if eid in held]:
                return last
        return owners

    def lookup_code_any(self, value_norm: str) -> list[tuple[str, str]]:
        """Lookup across all code systems, merging with overlay filtering."""
        merged: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for i, store in enumerate(self._stores):
            for entity_id, system in store.lookup_code_any(value_norm):
                pair = (entity_id, system)
                if pair in seen:
                    continue
                if self._is_overlay_blocked(i, entity_id):
                    continue
                seen.add(pair)
                merged.append(pair)
        in_use = {
            (entity_id, system): None
            for system in dict.fromkeys(system for _, system in merged)
            for entity_id in self.lookup_code(system, value_norm)
        }
        kept = [pair for pair in merged if pair in in_use]
        return list(dict.fromkeys([*kept, *in_use]))

    def lookup_name_exact(
        self, value_norm: str, name_kinds: set[str] | None = None
    ) -> list[str]:
        """Lookup by exact name, merging IDs from all stores."""
        return self._merge_ids_indexed(
            (i, store.lookup_name_exact(value_norm, name_kinds))
            for i, store in enumerate(self._stores)
        )

    def lookup_user_code(self, system: str, value_norm: str) -> list[str]:
        """Lookup by code in overlays and in the user rows of base stores."""
        return self._in_use(
            system,
            value_norm,
            lambda key: self._merge_ids_indexed(
                (
                    i,
                    store.lookup_code(system, key)
                    if self._overlay_policies[i] is not None
                    else store.lookup_user_code(system, key),
                )
                for i, store in enumerate(self._stores)
            ),
        )

    def lookup_user_name_exact(
        self, value_norm: str, name_kinds: set[str] | None = None
    ) -> list[str]:
        """Lookup by exact name in overlays and in the user rows of base stores."""
        return self._merge_ids_indexed(
            (
                i,
                store.lookup_name_exact(value_norm, name_kinds)
                if self._overlay_policies[i] is not None
                else store.lookup_user_name_exact(value_norm, name_kinds),
            )
            for i, store in enumerate(self._stores)
        )

    def user_relations(self, relation_type: str) -> list[tuple[str, RelationRecord]]:
        """Return the relations of overlays and of the user rows of base stores.

        As in ``get_relations``, a later layer replaces an earlier link between the
        same two entities, and an overlay links only the entities it may see.
        """
        links: dict[tuple[str, str], RelationRecord] = {}
        for i, store in enumerate(self._stores):
            rows = store.user_relations(relation_type)
            targets = {relation.target_id for _, relation in rows}
            if self._is_restricted(i):
                targets = self._visible_relation_endpoints(
                    targets, allow_external=False
                )
            links |= {
                (entity_id, relation.target_id): relation
                for entity_id, relation in rows
                if relation.target_id in targets
                and not self._is_overlay_blocked(i, entity_id)
            }
        return [(entity_id, relation) for (entity_id, _), relation in links.items()]

    def search_fulltext(
        self,
        query_norm: str,
        fields: set[str] | None = None,
        limit: int = 10,
    ) -> list[tuple[str, float, int]]:
        """Search fulltext, merging results from all stores."""

        def fallback(store: EntityStore, size: int) -> list[_SearchHit]:
            if isinstance(store, SQLiteEntityStore) and len(query_norm.split()) > 1:
                return store.search_fulltext(query_norm, fields, size, skip_phrase=True)
            return []

        return self._search(
            lambda store, size, _: store.search_fulltext(query_norm, fields, size),
            limit,
            fallback=fallback,
        )

    def _search_fulltext_in_scope(
        self,
        query_norm: str,
        limit: int,
        retain_eligible: Callable[[list[str]], list[str]],
        *,
        deadline: float | None = None,
    ) -> tuple[list[_SearchHit], bool]:
        def read(overlays: bool) -> tuple[list[_SearchHit], bool]:
            return self._scoped_fulltext_pool(
                query_norm, limit, retain_eligible, deadline=deadline, overlays=overlays
            )

        base, base_complete = read(overlays=False)
        overlay, overlay_complete = read(overlays=True)
        return _merge_pools(base, overlay, limit), base_complete and overlay_complete

    def _scoped_fulltext_pool(
        self,
        query_norm: str,
        limit: int,
        retain_eligible: Callable[[list[str]], list[str]],
        *,
        deadline: float | None,
        overlays: bool,
    ) -> tuple[list[_SearchHit], bool]:
        """Collect up to ``limit`` in-scope hits from the base or overlay stores."""
        results: list[_SearchHit] = []
        seen: set[str] = set()
        complete = True
        for index, store in enumerate(self._stores):
            if (self._overlay_policies[index] is not None) != overlays:
                continue

            def retain(ids: list[str], index: int = index) -> list[str]:
                return retain_eligible(
                    [
                        eid
                        for eid in ids
                        if eid not in seen and not self._is_overlay_blocked(index, eid)
                    ]
                )

            hits, store_complete = store._search_fulltext_in_scope(
                query_norm, limit - len(results), retain, deadline=deadline
            )
            complete &= store_complete
            results.extend(hits)
            seen.update(eid for eid, _, _ in hits)
            if len(results) >= limit:
                break
        return results, complete

    def _search_fulltext_for_ids(
        self,
        query_norm: str,
        eligible_ids: frozenset[str],
        limit: int,
    ) -> list[_SearchHit]:
        if not eligible_ids:
            return []

        def fallback(store: EntityStore, size: int) -> list[_SearchHit]:
            if isinstance(store, SQLiteEntityStore) and len(query_norm.split()) > 1:
                return store.search_fulltext(
                    query_norm,
                    limit=size,
                    skip_phrase=True,
                    _eligible_ids=eligible_ids,
                )
            return []

        return self._search(
            lambda store, size, _: store._search_fulltext_for_ids(
                query_norm, eligible_ids, size
            ),
            limit,
            fallback=fallback,
        )

    def bulk_get_entities(self, entity_ids: list[str]) -> dict[str, EntityRecord]:
        """Bulk get entities, merging each from all stores."""
        if not entity_ids:
            return {}

        store_results: list[tuple[int, dict[str, EntityRecord]]] = [
            (i, store.bulk_get_entities(entity_ids))
            for i, store in enumerate(self._stores)
        ]

        result: dict[str, EntityRecord] = {}
        all_ids = {eid for _, sr in store_results for eid in sr}

        for eid in all_ids:
            merged = self._merge_entity(
                eid, ((i, sr.get(eid)) for i, sr in store_results)
            )
            if merged is not None:
                result[eid] = merged

        return result

    def _suggest_entities(
        self,
        entity_ids: list[str],
        query_norm: str | None = None,
        *,
        deadline: float | None = None,
    ) -> dict[str, SuggestEntity]:
        """Read narrow rows, merging full records only where stores overlap."""
        result: dict[str, SuggestEntity] = {}
        shared: list[str] = []
        for i, store in enumerate(self._stores):
            visible = [
                eid for eid in entity_ids if not self._is_overlay_blocked(i, eid)
            ]
            for eid, entity in store._suggest_entities(
                visible, query_norm, deadline=deadline
            ).items():
                if eid in result:
                    shared.append(eid)
                else:
                    result[eid] = entity
        if shared:
            result.update(
                super()._suggest_entities(list(dict.fromkeys(shared)), query_norm)
            )
        return result

    def _merge_ids_indexed(
        self, indexed_sequences: Iterable[tuple[int, list[str]]]
    ) -> list[str]:
        """Merge ID lists preserving order, deduplicating, and filtering overlays."""
        merged: list[str] = []
        seen: set[str] = set()

        for store_index, ids in indexed_sequences:
            for eid in ids:
                if eid in seen:
                    continue
                if self._is_overlay_blocked(store_index, eid):
                    continue
                seen.add(eid)
                merged.append(eid)

        return merged

    def entity_types_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        # The merger preserves the first visible record's type.
        types: dict[str, str] = {}
        for i, store in enumerate(self._stores):
            unresolved = entity_ids - types.keys()
            if not unresolved:
                break
            types.update(store.entity_types_by_id(self._visible_in(i, unresolved)))
        return types

    @override
    def ids_with_other_type(
        self, entity_ids: set[str], types: frozenset[str]
    ) -> set[str]:
        found: set[str] = set()
        for i, store in enumerate(self._stores):
            found |= store.ids_with_other_type(self._visible_in(i, entity_ids), types)
        return found

    def codes_by_id(self, entity_ids: set[str], system: str) -> dict[str, str]:
        # The merger puts the codes of a later store first.
        codes: dict[str, str] = {}
        for i, store in enumerate(self._stores):
            codes.update(store.codes_by_id(self._visible_in(i, entity_ids), system))
        return codes

    @override
    def _validity_periods(self) -> Iterable[tuple[str, date | None, date | None]]:
        # Merged as EntityMerger does, without reading the records.
        periods: dict[str, tuple[date | None, date | None]] = {}
        for i, store in enumerate(self._stores):
            for eid, start, end in store._validity_periods():
                if not self._is_overlay_blocked(i, eid):
                    earlier = periods.get(eid, (None, None))
                    periods[eid] = (start or earlier[0], end or earlier[1])
        return [(eid, start, end) for eid, (start, end) in periods.items()]

    def _visible_in(self, store_index: int, entity_ids: set[str]) -> set[str]:
        return {
            eid for eid in entity_ids if not self._is_overlay_blocked(store_index, eid)
        }

    def _ids_with_type(
        self,
        entity_ids: set[str],
        include: frozenset[str] | None,
        exclude: frozenset[str] | None = None,
        *,
        dotted: bool = True,
    ) -> set[str]:
        types = self.entity_types_by_id(entity_ids)
        if dotted:

            def matches(entity_type: str, prefixes: frozenset[str]) -> bool:
                return any(
                    entity_type == prefix or entity_type.startswith(f"{prefix}.")
                    for prefix in prefixes
                )

            return {
                eid
                for eid, entity_type in types.items()
                if (include is None or matches(entity_type, include))
                and (not exclude or not matches(entity_type, exclude))
            }

        def patterns(prefixes: frozenset[str] | None) -> list[re.Pattern[str]]:
            # SQLite's direct type queries use LIKE, including its ASCII-only
            # case folding and wildcard handling.
            return [
                re.compile(
                    re.escape(prefix).replace("%", ".*").replace("_", "."),
                    re.IGNORECASE | re.ASCII | re.DOTALL,
                )
                for prefix in prefixes or ()
            ]

        included, excluded = patterns(include), patterns(exclude)
        return {
            eid
            for eid, entity_type in types.items()
            if (not included or any(p.match(entity_type) for p in included))
            and not any(p.match(entity_type) for p in excluded)
        }

    def _overlay_visible_ids(
        self,
        store_index: int,
        include: _TypeFilter,
        exclude: _TypeFilter = None,
        *,
        dotted: bool = True,
    ) -> tuple[frozenset[str], int] | None:
        """Return a store's IDs that this view can show, and how many it hides.

        A store hides an ID when the ID is blocked or its merged type fails the
        filter. ``None`` means the store hides nothing. The first store applies
        the type filter in its own query, and an unrestricted store with no
        type filter has no hidden rows.
        """
        typed = store_index > 0 and bool(include or exclude)
        if not typed and not self._is_restricted(store_index):
            return None
        key = (store_index, include, exclude, dotted)
        if key in self._visible_ids_memo:
            return self._visible_ids_memo[key]
        ids = self._stores[store_index].all_entity_ids()
        visible = {eid for eid in ids if not self._is_overlay_blocked(store_index, eid)}
        if typed:
            visible = self._ids_with_type(visible, include, exclude, dotted=dotted)
        if len(self._visible_ids_memo) >= _VISIBLE_IDS_MEMO_SIZE:
            self._visible_ids_memo.clear()
        result = (frozenset(visible), len(ids) - len(visible))
        self._visible_ids_memo[key] = result
        return result

    def all_entity_ids(self) -> set[str]:
        return {
            eid
            for i, store in enumerate(self._stores)
            for eid in store.all_entity_ids()
            if not self._is_overlay_blocked(i, eid)
        }

    def _name_rows(
        self,
        read: Callable[
            [EntityStore, frozenset[str] | None, frozenset[str] | None],
            Iterator[_NameRow],
        ],
        include: frozenset[str] | None,
        exclude: frozenset[str] | None = None,
        *,
        dotted: bool = False,
    ) -> Iterator[_NameRow]:
        """Stream base rows as the base yields them, then new overlay rows.

        Only an overlay row can repeat a base row, so the overlay rows are held
        in memory (an augment is small) and each base row drops its twin from
        them. Base rows are never collected, so a base with millions of names
        costs no extra memory.
        """
        overlay_rows: dict[_NameRow, None] = {}
        for i, store in enumerate(self._stores):
            if self._overlay_policies[i] is not None:
                for row in self._store_name_rows(
                    i, store, read, include, exclude, dotted=dotted
                ):
                    overlay_rows.setdefault(row)
        for i, store in enumerate(self._stores):
            if self._overlay_policies[i] is None:
                for row in self._store_name_rows(
                    i, store, read, include, exclude, dotted=dotted
                ):
                    overlay_rows.pop(row, None)
                    yield row
        yield from overlay_rows

    def _store_name_rows(
        self,
        store_index: int,
        store: EntityStore,
        read: Callable[
            [EntityStore, frozenset[str] | None, frozenset[str] | None],
            Iterator[_NameRow],
        ],
        include: frozenset[str] | None,
        exclude: frozenset[str] | None,
        *,
        dotted: bool,
    ) -> Iterator[_NameRow]:
        i = store_index
        # Resolve visibility before opening the name stream: a SQLite store
        # may have just one pooled connection. Later layers can carry a
        # different type from the first record for the same ID.
        visibility = self._overlay_visible_ids(i, include, exclude, dotted=dotted)
        if visibility is None:
            yield from read(store, None if i else include, None if i else exclude)
            return
        visible, _ = visibility
        if not visible:
            return
        for row in read(store, None if i else include, None if i else exclude):
            if row[1] in visible:
                yield row

    def iter_names(
        self,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        with_name_meta: bool = False,
    ) -> Iterator[tuple[str, str]] | Iterator[tuple[str, str, str, str]]:
        yield from self._name_rows(
            lambda store, include, _: store.iter_names(
                entity_type_prefixes=include, with_name_meta=with_name_meta
            ),
            entity_type_prefixes,
        )

    def iter_suggest_names(
        self,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        entity_type_exclude_prefixes: frozenset[str] | None = None,
    ) -> Iterator[tuple[str, str, str, str]]:
        return self._name_rows(
            lambda store, include, exclude: store.iter_suggest_names(
                entity_type_prefixes=include, entity_type_exclude_prefixes=exclude
            ),
            entity_type_prefixes,
            entity_type_exclude_prefixes,
            dotted=True,
        )

    @override
    def _iter_whole_names(self) -> Iterator[tuple[str, str, str, str]]:
        return self._name_rows(lambda store, *_: store._iter_whole_names(), None)

    def get_relations(
        self, entity_id: str, relation_type: str | None = None
    ) -> list[str]:
        return self._relation_ids(
            entity_id, lambda store: store.get_relations(entity_id, relation_type)
        )

    def relation_targets(
        self, entity_ids: Collection[str], relation_type: str
    ) -> set[str] | None:
        # A later layer can hide an entity or a link, so this can hold more IDs.
        found: set[str] = set()
        for store in self._stores:
            targets = store.relation_targets(entity_ids, relation_type)
            if targets is None:
                return None
            found |= targets
        return found

    def get_relations_as_of(
        self, entity_id: str, relation_type: str, as_of: date
    ) -> list[str]:
        return self._relation_ids(
            entity_id,
            lambda store: store.get_relations(entity_id, relation_type),
            lambda store: store.get_relations_as_of(entity_id, relation_type, as_of),
        )

    def get_reverse_relations(
        self, target_id: str, relation_type: str, *, as_of: date | None = None
    ) -> list[str]:
        return self.bulk_get_reverse_relations(
            [target_id], relation_type, as_of=as_of
        ).get(target_id, [])

    def bulk_get_reverse_relations(
        self,
        target_ids: Collection[str],
        relation_type: str,
        *,
        as_of: date | None = None,
    ) -> dict[str, list[str]]:
        targets = self._visible_relation_endpoints(set(target_ids), allow_external=True)
        # See _relation_ids for the edges a restricted overlay may add.
        strict_targets: set[str] | None = None
        active_by_target: dict[str, dict[str, bool]] = defaultdict(dict)
        for i, store in enumerate(self._stores):
            readable = targets
            if self._is_restricted(i):
                if strict_targets is None:
                    strict_targets = self._visible_relation_endpoints(
                        targets, allow_external=False
                    )
                readable = strict_targets
            edges = store.bulk_get_reverse_relations(readable, relation_type)
            if not edges:
                continue
            active = (
                store.bulk_get_reverse_relations(readable, relation_type, as_of=as_of)
                if as_of is not None
                else edges
            )
            for target_id, sources in edges.items():
                current = set(active.get(target_id, ()))
                active_by_target[target_id].update(
                    (eid, eid in current)
                    for eid in sources
                    if not self._is_overlay_blocked(i, eid)
                )
        visible = self._visible_relation_endpoints(
            {
                eid
                for sources in active_by_target.values()
                for eid, active in sources.items()
                if active
            },
            allow_external=False,
        )
        return {
            target_id: kept
            for target_id, sources in active_by_target.items()
            if (kept := [eid for eid in sources if sources[eid] and eid in visible])
        }

    def _visible_relation_endpoints(
        self, ids: set[str], *, allow_external: bool
    ) -> set[str]:
        # An endpoint is visible when a base or a non-blocked overlay holds it.
        # With allow_external, an endpoint no store holds is accepted too, since
        # another domain or an unloaded module may supply it. Only endpoints
        # known to be blocked are hidden.
        if allow_external and self._base_entity_ids is None:
            return ids
        visible = ids & (self._base_entity_ids or set())
        blocked: set[str] = set()
        for i, store in enumerate(self._stores):
            if self._base_entity_ids is not None and self._overlay_policies[i] is None:
                continue
            remaining = ids - visible
            if not remaining:
                break
            for eid in store.entity_types_by_id(remaining):
                if self._is_overlay_blocked(i, eid):
                    blocked.add(eid)
                else:
                    visible.add(eid)
        if allow_external:
            visible.update(ids - blocked)
        return visible

    def _relation_ids(
        self,
        anchor: str,
        read_all: Callable[[EntityStore], list[str]],
        read_active: Callable[[EntityStore], list[str]] | None = None,
    ) -> list[str]:
        if not self._visible_relation_endpoints({anchor}, allow_external=False):
            return []
        # An endpoint outside this view is accepted on the authority of the
        # layer that wrote the edge. A restricted overlay may only link
        # entities visible here, so its other edges are dropped before they
        # can shadow another layer's edge.
        edges: list[tuple[int, list[str], set[str] | None]] = []
        for i, store in enumerate(self._stores):
            if self._is_overlay_blocked(i, anchor):
                continue
            ids = read_all(store)
            if not ids:
                continue
            active = set(read_active(store)) if read_active is not None else None
            edges.append((i, ids, active))
        strict_targets: set[str] = set()
        restricted_targets = {
            eid for i, ids, _ in edges if self._is_restricted(i) for eid in ids
        }
        if restricted_targets:
            strict_targets = self._visible_relation_endpoints(
                restricted_targets, allow_external=False
            )
        # Keep the first occurrence's order and the last visible edge's
        # validity. An expired replacement must still shadow an active edge.
        active_by_id: dict[str, bool] = {}
        for i, ids, active in edges:
            for eid in ids:
                if self._is_restricted(i) and eid not in strict_targets:
                    continue
                active_by_id[eid] = active is None or eid in active
        visible = self._visible_relation_endpoints(
            {eid for eid, active in active_by_id.items() if active},
            allow_external=True,
        )
        return [eid for eid in active_by_id if eid in visible]

    def entity_ids_by_type(self, entity_type: str) -> set[str] | None:
        # An earlier layer can give an ID another type, so this can hold more IDs.
        found: set[str] = set()
        for store in self._stores:
            ids = store.entity_ids_by_type(entity_type)
            if ids is None:
                return None
            found |= ids
        return found

    def list_entities_by_type(self, entity_type: str) -> list[EntityRecord]:
        ids = self._merge_ids_indexed(
            (
                i,
                [
                    entity.entity_id
                    for entity in store.list_entities_by_type(entity_type)
                ],
            )
            for i, store in enumerate(self._stores)
        )
        entities = self.bulk_get_entities(ids)
        return [
            entities[eid]
            for eid in ids
            if eid in entities and entities[eid].entity_type == entity_type
        ]

    def name_languages(self) -> frozenset[str] | None:
        return union_unless_unknown(store.name_languages() for store in self._stores)

    def relation_types(self) -> frozenset[str] | None:
        merged: set[str] = set()
        for store in self._stores:
            types = store.relation_types()
            if types is None:
                return None
            merged.update(types)
        return frozenset(merged)

    def search_prefix(
        self, query_norm: str, field: str, limit: int = 10
    ) -> list[_SearchHit]:
        return self._search(
            lambda store, size, _: store.search_prefix(query_norm, field, size),
            limit,
        )

    @property
    def _suggest_prefix_covers_infix(self) -> bool:
        return all(store._suggest_prefix_covers_infix for store in self._stores)

    def _search_suggest_prefix(
        self,
        query_norm: str,
        entity_types: frozenset[str] | None,
        limit: int,
        *,
        deadline: float | None = None,
    ) -> list[_SearchHit]:
        if entity_types == frozenset():
            return []
        return self._search(
            lambda store, size, prefixes: store._search_suggest_prefix(
                query_norm,
                prefixes,
                size,
                deadline=deadline,
            ),
            limit,
            entity_types,
            per_layer=True,
        )

    def search_token_infix(
        self,
        query_norm: str,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        limit: int = 10,
    ) -> list[_SearchHit]:
        return self._search(
            lambda store, size, prefixes: store.search_token_infix(
                query_norm, entity_type_prefixes=prefixes, limit=size
            ),
            limit,
            entity_type_prefixes,
            dotted_types=False,
        )

    def _search(
        self,
        read: Callable[[EntityStore, int, frozenset[str] | None], list[_SearchHit]],
        limit: int,
        type_prefixes: frozenset[str] | None = None,
        *,
        fallback: Callable[[EntityStore, int], list[_SearchHit]] | None = None,
        dotted_types: bool = True,
        per_layer: bool = False,
    ) -> list[_SearchHit]:
        """Search the base and overlay stores as separate pools, then merge them.

        With ``per_layer``, every store contributes up to ``limit`` hits and the
        caller trims the result. Suggestions rank names across layers, so each
        layer needs a place in the pool first.
        """
        base = self._search_pool(
            read,
            limit,
            type_prefixes,
            fallback=fallback,
            dotted_types=dotted_types,
            per_layer=per_layer,
            overlays=False,
        )
        overlay = self._search_pool(
            read,
            limit,
            type_prefixes,
            fallback=fallback,
            dotted_types=dotted_types,
            per_layer=per_layer,
            overlays=True,
        )
        # Every layer's hits survive when the caller trims the result itself.
        slots = len(base) + len(overlay) if per_layer else limit
        return _merge_pools(base, overlay, slots)

    def _search_pool(
        self,
        read: Callable[[EntityStore, int, frozenset[str] | None], list[_SearchHit]],
        limit: int,
        type_prefixes: frozenset[str] | None,
        *,
        fallback: Callable[[EntityStore, int], list[_SearchHit]] | None,
        dotted_types: bool,
        per_layer: bool,
        overlays: bool,
    ) -> list[_SearchHit]:
        """Collect up to ``limit`` visible hits from the base or overlay stores.

        Each store is read once, at ``limit`` plus the number of rows it can
        hide, so its page holds ``limit`` visible hits whenever it has them.
        """
        results: list[_SearchHit] = []
        seen: set[str] = set()
        for i, store in enumerate(self._stores):
            if (self._overlay_policies[i] is not None) != overlays:
                continue
            visibility = self._overlay_visible_ids(
                i, type_prefixes, dotted=dotted_types
            )
            visible: frozenset[str] | None = None
            size = limit
            if visibility is not None:
                visible, hidden = visibility
                if not visible:
                    continue
                size += hidden

            page = read(store, size, None if i else type_prefixes)
            hits = _visible_hits(page, visible)
            if page and not hits and fallback is not None:
                # Every phrase hit is hidden. Try SQLite's reordered token
                # match, which an otherwise matching phrase suppresses.
                hits = _visible_hits(fallback(store, size), visible)
            target = len(results) + limit if per_layer else limit
            for hit in hits:
                if hit[0] in seen:
                    continue
                seen.add(hit[0])
                results.append(hit)
                if len(results) >= target:
                    break
            if not per_layer and len(results) >= limit:
                break
        return results

    def code_systems(self) -> frozenset[str]:
        """Return the code vocabulary of the visible catalogue."""
        return visible_code_systems(self._stores, self._overlay_policies)

    def attribute_names(self) -> frozenset[str]:
        """Return the attribute names of the visible catalogue."""
        return visible_attribute_names(self._stores, self._overlay_policies)
