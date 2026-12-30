"""SymSpell-based typo-tolerant source for geo entities."""

from collections.abc import Mapping, Sequence
from typing import override

from resolvekit._core.engine.tier_utils import SPELLING_EDITS_SIGNAL
from resolvekit._core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
)
from resolvekit._core.store import EntityStore
from resolvekit._packs._places import small_place_scope
from resolvekit._packs.geo.sources._short_input import stops_source
from resolvekit._packs.geo.sources.query_shapes import (
    is_geo_code_like_query,
    is_subdivision_code_query,
)
from resolvekit._shared.sources import SymSpellSource

# A SymSpell correction within this many edits also counts as an exact_name hit,
# so that "Mexco" is not scored by the weaker fuzzy heuristic.
SYMSPELL_EXACT_NAME_MAX_EDIT_DISTANCE = 1

# Shorter queries have ambiguous one-edit corrections ("Pers" to Peru, "Turk" to
# Turkey or Turks, "Neth" to Niger), so their hits are not promoted to exact_name.
SYMSPELL_EXACT_NAME_MIN_QUERY_LEN = 5

# Applied to prefix search scores when no dictionary is available.
_PREFIX_SCORE_FACTOR = 0.8


def _is_small_only_entity_types(entity_types: frozenset[str] | None) -> bool:
    """Return True when every declared entity type belongs to the SMALL group.

    Used by both GeoSymSpellSource and GeoFuzzyRetrievalSource to skip the LARGE
    index for queries that are typed exclusively to small-tier entities.
    """
    return small_place_scope(entity_types) is not None


def is_stored_name(found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
    """Whether the text is the name of a place, so that its spelling is right.

    A country close to the text would beat the place, because it ranks higher. That
    matters when several places share the name. One owner ends the search.
    """
    return any(
        ev.match_tier is MatchTier.EXACT_NAME
        and SPELLING_EDITS_SIGNAL not in ev.signals
        for evidence in found.values()
        for ev in evidence
    )


class GeoSymSpellSource(SymSpellSource):
    """SymSpell-based typo tolerance for geo entities.

    Uses edit distance to find candidates for misspelled queries.
    Optional artifact per DataPack - only active if symspell dict exists.
    Falls back to prefix search when dictionary is unavailable.

    The SymSpell index is built lazily on first use (see ``SymSpellSource``).

    When ``large_tier=True``, this source covers admin2-5 / cities.  Queries
    whose ``ResolutionContext.entity_types`` contain only SMALL-group types
    (countries, admin1, regions, continents, continental unions) are skipped so
    the LARGE index is never built for country-only resolvers.
    """

    def __init__(
        self,
        dictionary_path: str | None = None,
        max_edit_distance: int = 2,
        prefix_length: int = 7,
        name: str = "geo_symspell",
        large_tier: bool = False,
        use_compiled_cache: bool = False,
    ):
        super().__init__(
            name=name,
            domain="geo",
            dictionary_path=dictionary_path,
            max_edit_distance=max_edit_distance,
            prefix_length=prefix_length,
            use_compiled_cache=use_compiled_cache,
        )
        self._large_tier = large_tier

    @override
    def should_skip(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        return is_stored_name(found)

    def _generate_fallback(
        self, text_norm: str, store: EntityStore, budget: int
    ) -> list[CandidateEvidence]:
        """Fallback: generate candidates using prefix search."""
        evidence: list[CandidateEvidence] = []

        prefix = text_norm[:4] if len(text_norm) >= 4 else text_norm

        results = store.search_prefix(prefix, "name", limit=budget)

        for entity_id, score, rank in results:
            edit_score = score * _PREFIX_SCORE_FACTOR

            evidence.append(
                CandidateEvidence(
                    entity_id=entity_id,
                    source_name=self.name,
                    raw_score=edit_score,
                    rank=rank,
                    matched_field="symspell",
                    matched_value=text_norm,
                    match_tier=MatchTier.FALLBACK,
                )
            )

        return evidence

    @override
    def _process_suggestion(
        self,
        *,
        corrected: str,
        edit_distance: int,
        entity_id: str,
        text_norm: str,
        rank: int,
    ) -> list[CandidateEvidence]:
        """Emit evidence for a correction, adding an exact_name record for a close one.

        A second record with ``match_tier=EXACT_NAME`` is added when the correction is
        within SYMSPELL_EXACT_NAME_MAX_EDIT_DISTANCE edits and the query has at least
        SYMSPELL_EXACT_NAME_MIN_QUERY_LEN characters.
        """
        records = [
            record.model_copy(update={"match_tier": self.tier})
            for record in super()._process_suggestion(
                corrected=corrected,
                edit_distance=edit_distance,
                entity_id=entity_id,
                text_norm=text_norm,
                rank=rank,
            )
        ]
        if (
            edit_distance <= SYMSPELL_EXACT_NAME_MAX_EDIT_DISTANCE
            and len(text_norm) >= SYMSPELL_EXACT_NAME_MIN_QUERY_LEN
        ):
            records += [
                record.model_copy(
                    update={
                        "source_name": f"{self.name}_exact_name",
                        "matched_field": "exact_name",
                        "match_tier": MatchTier.EXACT_NAME,
                    }
                )
                for record in records
            ]
        return records

    @override
    def warm(self) -> None:
        # The LARGE tier (admin2-5 / cities) is loaded on first use, because many
        # workloads never issue a LARGE-tier query. SMALL tier is cheap and warms
        # normally.
        if self._large_tier:
            return
        super().warm()

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        """Skip typo correction for obvious code-like inputs and degenerate
        short/noise inputs (single letters, ``#N/A``).

        When this is the LARGE-tier source, also skip if the query context
        declares only SMALL-group entity types, so that the LARGE index is never built
        for country/admin1-only resolvers.
        """
        if self._large_tier and _is_small_only_entity_types(ctx.context.entity_types):
            return []
        if stops_source(ctx, self.name):
            return []
        if is_geo_code_like_query(ctx.query.raw_text, ctx.text_norm):
            return []
        if is_subdivision_code_query(ctx.text_norm, ctx.store):
            return []
        return super().generate(ctx)
