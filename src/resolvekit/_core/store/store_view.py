"""StoreView, a union of reads over several stores.

Wraps an ordered list of ``(pack_id, store)`` pairs. ``MultiPackRunner`` passes the
stores of all its packs, and ``PipelineRunner`` the one of its pack. Accessors iterate
in insertion order, union results, and dedup by entity_id.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import date

from resolvekit._core.linking.retired import RetiredRecords
from resolvekit._core.model import EntityRecord
from resolvekit._core.store.interface import EntityStore, union_unless_unknown


class StoreView:
    """Multi-store data-access union over an ordered list of ``(pack_id, store)`` pairs."""

    def __init__(
        self,
        stores: list[tuple[str, EntityStore]],
        *,
        retired: RetiredRecords | None = None,
    ) -> None:
        """Create the view.

        Args:
            stores: The pack ID and store of each pack.
            retired: The retired records of the resolver, when it has other packs
                than these.
        """
        self._stores = stores
        self.retired = retired or RetiredRecords([store for _, store in stores])
        self._relation_type_index: list[frozenset[str] | None] = [
            store.relation_types() for _, store in self._stores
        ]

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        """Return the first EntityRecord found for *entity_id*, or None.

        A retired ID that no pack holds returns the record that replaced it.
        """
        for candidate in (entity_id, self.retired.replacement_of(entity_id)):
            if candidate is None:
                continue
            for _, store in self._stores:
                entity = store.get_entity(candidate)
                if entity is not None:
                    return entity
        return None

    def bulk_get_entities(self, entity_ids: list[str]) -> dict[str, EntityRecord]:
        """Return entities for *entity_ids*, first store wins per ID; missing IDs omitted.

        A retired ID has the record that replaced it, as in ``get_entity``.
        """
        result: dict[str, EntityRecord] = {}
        remaining = list(entity_ids)
        for _, store in self._stores:
            if not remaining:
                break
            found = store.bulk_get_entities(remaining)
            result.update(found)
            remaining = [eid for eid in remaining if eid not in result]
        for entity_id in remaining:
            if self.retired.replacement_of(entity_id) is not None and (
                entity := self.get_entity(entity_id)
            ):
                result[entity_id] = entity
        return result

    def entity_types_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        """Return the type of each entity. Missing and retired IDs are left out."""
        types: dict[str, str] = {}
        for _, store in self._stores:
            if not (remaining := entity_ids - types.keys()):
                break
            types.update(store.entity_types_by_id(remaining))
        return types

    def ids_with_other_type(
        self, entity_ids: set[str], types: frozenset[str]
    ) -> set[str]:
        """Return those of *entity_ids* that have one of *types* in another module.

        Two of resolvekit's modules can hold one place under different types. Its
        record has the type of the first.
        """
        found: set[str] = set()
        remaining = entity_ids
        for i, (_, store) in enumerate(self._stores, 1):
            if not remaining:
                break
            found |= store.ids_with_other_type(remaining, types)
            if i < len(self._stores):
                remaining = remaining - store.entity_types_by_id(remaining).keys()
        return found

    def canonical_names_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        """Return the name of each entity. Missing and retired IDs are left out."""
        names: dict[str, str] = {}
        for _, store in self._stores:
            if not (remaining := entity_ids - names.keys()):
                break
            names.update(store.canonical_names_by_id(remaining))
        return names

    def codes_by_id(self, entity_ids: set[str], system: str) -> dict[str, str]:
        """Return the code in *system* of each entity.

        Retired IDs and entities without such a code are left out.
        """
        codes: dict[str, str] = {}
        remaining = entity_ids
        for i, (_, store) in enumerate(self._stores, 1):
            if not remaining:
                break
            # The first store that holds an ID answers for it, code or no code.
            held = (
                remaining
                if i == len(self._stores)
                else set(store.entity_types_by_id(remaining))
            )
            codes.update(store.codes_by_id(held, system))
            remaining = remaining - held
        return codes

    def lookup_code(
        self,
        system: str,
        value_norm: str,
        *,
        pack_filter: frozenset[str] | None = None,
        user_only: bool = False,
    ) -> list[str]:
        """Return entity IDs matching *system*/*value_norm*, deduped.

        With ``user_only``, keep only hits from user data (see
        ``EntityStore.lookup_user_code``). A code that only a retired record had
        finds the record that replaced it.
        """
        seen: set[str] = set()
        result: list[str] = []
        for pack_id, store in self._stores:
            if pack_filter is not None and pack_id not in pack_filter:
                continue
            lookup = store.lookup_user_code if user_only else store.lookup_code
            for eid in lookup(system, value_norm):
                if eid not in seen:
                    seen.add(eid)
                    result.append(eid)
        if not result and not user_only:
            replaced = self.owners_after_retirement(system, value_norm, pack_filter)
            result = [eid for _, eid in replaced]
        return result

    def owners_after_retirement(
        self,
        system: str,
        value_norm: str,
        pack_filter: frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Return the replacement of the record that had a code, with its pack."""
        entity_id = self.retired.replacement_for_code(system, value_norm)
        if entity_id is None:
            return []
        return [
            (pack_id, entity_id)
            for pack_id, store in self._stores
            if (pack_filter is None or pack_id in pack_filter)
            and store.get_entity(entity_id) is not None
        ][:1]

    def lookup_code_attributed(
        self,
        *,
        system: str,
        value_norm: str,
        pack_filter: frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Return ``(pack_id, entity_id)`` pairs, deduped by entity_id."""
        seen: set[str] = set()
        result: list[tuple[str, str]] = []
        for pack_id, store in self._stores:
            if pack_filter is not None and pack_id not in pack_filter:
                continue
            for eid in store.lookup_code(system, value_norm):
                if eid not in seen:
                    seen.add(eid)
                    result.append((pack_id, eid))
        return result or self.owners_after_retirement(system, value_norm, pack_filter)

    def lookup_name_exact(
        self,
        *,
        value: str,
        pack_filter: frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Return ``(pack_id, entity_id)`` pairs for an exact name match, deduped."""
        seen: set[str] = set()
        result: list[tuple[str, str]] = []
        for pack_id, store in self._stores:
            if pack_filter is not None and pack_id not in pack_filter:
                continue
            for eid in store.lookup_name_exact(value):
                if eid not in seen:
                    seen.add(eid)
                    result.append((pack_id, eid))
        return result

    def get_reverse_relations(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: date | None = None,
    ) -> list[str]:
        """Return entity IDs with *relation_type* pointing to *entity_id*, deduped.

        A link to a retired ID points to its replacement. The IDs are not sorted.
        """
        found = self.bulk_get_reverse_relations(
            entity_ids=[entity_id], relation_type=relation_type, as_of=as_of
        )
        return found.get(entity_id, [])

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
        former = {
            old_id: entity_id
            for entity_id in entity_ids
            for old_id in self.retired.former_ids(entity_id)
        }
        targets = [*entity_ids, *former] if former else entity_ids
        result: dict[str, list[str]] = {}
        for i, (_, store) in enumerate(self._stores):
            rv = self._relation_type_index[i]
            if rv is not None and relation_type not in rv:
                continue
            found = store.bulk_get_reverse_relations(
                targets, relation_type, as_of=as_of
            )
            for linked_id, sources in found.items():
                target_id = former.get(linked_id, linked_id)
                known = result.get(target_id)
                result[target_id] = (
                    list(dict.fromkeys(known + sources)) if known else sources
                )
        return result

    def get_relations_as_of(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: date,
    ) -> frozenset[str]:
        """Return target entity IDs for relations active on *as_of*, unioned."""
        result: set[str] = set()
        for i, (_, store) in enumerate(self._stores):
            rv = self._relation_type_index[i]
            if rv is not None and relation_type not in rv:
                continue
            result.update(store.get_relations_as_of(entity_id, relation_type, as_of))
        return frozenset(result)

    def list_entities_by_type(
        self,
        *,
        entity_type: str,
    ) -> list[EntityRecord]:
        """Return all entities of *entity_type* across all stores, deduped."""
        seen: set[str] = set()
        result: list[EntityRecord] = []
        for _, store in self._stores:
            for entity in store.list_entities_by_type(entity_type):
                if entity.entity_id not in seen:
                    seen.add(entity.entity_id)
                    result.append(entity)
        return result

    def available_code_systems(self) -> frozenset[str]:
        """Return the union of code systems across all stores."""
        systems: set[str] = set()
        for _, store in self._stores:
            systems.update(store.code_systems())
        return frozenset(systems)

    def name_languages(self) -> frozenset[str] | None:
        """Return the languages of the names in all stores, or None if unknown."""
        return union_unless_unknown(store.name_languages() for _, store in self._stores)

    def available_attributes(self) -> frozenset[str]:
        """Return the union of attribute names across all stores."""
        return frozenset().union(
            *(store.attribute_names() for _, store in self._stores)
        )
