"""Fuzzy matching source for geo entities."""

from typing import override

from resolvekit.core.model import CandidateEvidence, EntityRecord, GenerationContext
from resolvekit.packs.geo.sources._short_input import short_input_blocked
from resolvekit.shared.sources import FuzzySource

# Below this many existing candidates, fall back to per-entity cached fetches
# instead of the bulk_get_entities query that hits SQLite for entities, names,
# codes, and relations. Most queries have 1-3 candidates and benefit from the
# per-instance LRU cache on get_entity.
_BULK_FETCH_THRESHOLD = 8


class GeoFuzzySource(FuzzySource):
    """Fuzzy matching source for geo entities.

    Uses edit distance and token similarity to rerank existing candidates.
    This is a "lazy" source - it only refines candidates from other sources.
    """

    def __init__(self, edit_weight: float = 0.6, token_weight: float = 0.4):
        super().__init__(
            name="geo_fuzzy",
            domain="geo",
            edit_weight=edit_weight,
            token_weight=token_weight,
        )

    @override
    def _fetch(
        self, ctx: GenerationContext, entity_ids: list[str]
    ) -> dict[str, EntityRecord]:
        if len(entity_ids) > _BULK_FETCH_THRESHOLD:
            return super()._fetch(ctx, entity_ids)
        found = ((key, ctx.store.get_entity(key)) for key in entity_ids)
        return {key: entity for key, entity in found if entity is not None}

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        # A noise token like "#N/A" must not gain confidence from a rerank.
        if short_input_blocked(ctx.query.raw_text, ctx.text_norm, ctx.context):
            return []
        return super().generate(ctx)
