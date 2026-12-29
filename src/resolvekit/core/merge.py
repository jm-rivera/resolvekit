"""Entity merging for overlay composition.

Implements the merge semantics for combining base and overlay entities:
- Scalars: Later pack wins, except for the prominence and country code
- Lists (names, codes, relations): Union with deduplication
- Dicts (attributes): Deep merge, later wins on conflict
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

from resolvekit.core.model.entity import (
    EntityRecord,
)

if TYPE_CHECKING:
    from resolvekit.core.linking import Normalizer

T = TypeVar("T")


class EntityMerger:
    """Merges entities from multiple packs.

    Uses a Normalizer for deduplication of names and codes.
    """

    def __init__(self, normalizer: "Normalizer"):
        """Initialize the merger with a normalizer."""
        self._normalizer = normalizer

    def merge(
        self,
        base: EntityRecord,
        overlay: EntityRecord,
        *,
        preserve_canonical_name: bool = False,
    ) -> EntityRecord:
        """Merge an overlay entity onto a base entity.

        Merge rules:
        - entity_id, entity_type: Preserved from base
        - canonical_name, canonical_name_norm: Overlay wins if non-empty and
          the caller permits renaming
        - names: Union with deduplication (normalized value, kind, language, script)
        - codes: Union with deduplication (system + normalized value)
        - relations: Union with deduplication (relation_type + target_id)
        - valid_from, valid_until: Overlay wins if not None
        - attributes: Deep merge, overlay wins on conflict
        - prominence, country_code: Base wins if not None
        """
        return EntityRecord(
            entity_id=base.entity_id,
            entity_type=base.entity_type,
            canonical_name=base.canonical_name
            if preserve_canonical_name
            else overlay.canonical_name or base.canonical_name,
            canonical_name_norm=base.canonical_name_norm
            if preserve_canonical_name
            else overlay.canonical_name_norm or base.canonical_name_norm,
            names=self._merge_with_key(
                base.names,
                overlay.names,
                lambda n: (
                    self._normalizer.normalize_name(n.value),
                    n.kind,
                    n.lang or "",
                    n.script or "",
                ),
            ),
            codes=self._merge_with_key(
                base.codes,
                overlay.codes,
                lambda c: (
                    c.system,
                    self._normalizer.normalize_code(c.system, c.value),
                ),
            ),
            relations=self._merge_with_key(
                base.relations,
                overlay.relations,
                lambda r: (r.relation_type, r.target_id),
            ),
            valid_from=overlay.valid_from if overlay.valid_from else base.valid_from,
            valid_until=overlay.valid_until
            if overlay.valid_until
            else base.valid_until,
            attributes={**base.attributes, **overlay.attributes},
            prominence=overlay.prominence
            if base.prominence is None
            else base.prominence,
            country_code=overlay.country_code
            if base.country_code is None
            else base.country_code,
        )

    def _merge_with_key(
        self,
        base_items: list[T],
        overlay_items: list[T],
        key_fn: Callable[[T], tuple],
    ) -> list[T]:
        """Merge lists with deduplication using a key function.

        Overlay items take precedence; base items added if key not seen.
        """
        seen: set[tuple] = set()
        result: list[T] = []

        for item in overlay_items:
            key = key_fn(item)
            if key not in seen:
                seen.add(key)
                result.append(item)

        for item in base_items:
            key = key_fn(item)
            if key not in seen:
                seen.add(key)
                result.append(item)

        return result
