"""Fuzzy retrieval source for geo entities."""

from typing import override

from resolvekit._core.model import CandidateEvidence, GenerationContext
from resolvekit._core.store import EntityStore
from resolvekit._core.store.name_index import WHOLE_NAME
from resolvekit._packs.geo.sources._acronym_typos import without_group_acronym_typos
from resolvekit._packs.geo.sources._other_meanings import without_other_places
from resolvekit._packs.geo.sources._region_typos import changes_region
from resolvekit._packs.geo.sources._short_input import stops_source
from resolvekit._packs.geo.sources.query_shapes import SUBDIVISION_PATTERN
from resolvekit._packs.geo.sources.symspell import _is_small_only_entity_types
from resolvekit._shared.sources.fuzzy_retrieval_base import FuzzyRetrievalSource


class GeoFuzzyRetrievalSource(FuzzyRetrievalSource):
    """Fuzzy retrieval source for geo entities.

    Corrects individual words in the query using SymSpell and looks up the
    corrected phrase. Unlike GeoFuzzySource (which reranks existing candidates),
    this source retrieves candidates independently for typo-heavy queries where
    no other source finds matches.

    When ``large_tier=True``, this source covers admin2-5 / cities and skips
    queries typed exclusively to SMALL-group entity types so the LARGE index is
    never built for country-only resolvers.
    """

    def __init__(
        self,
        dictionary_path: str | None = None,
        name: str = "geo_fuzzy_retrieval",
        large_tier: bool = False,
    ):
        super().__init__(
            name=name,
            domain="geo",
            dictionary_path=dictionary_path,
            name_kinds={"canonical", "alias", "endonym", "exonym", WHOLE_NAME},
        )
        self._large_tier = large_tier

    @override
    def _accepted(
        self, text_norm: str, corrected: str, entity_ids: list[str], store: EntityStore
    ) -> list[str]:
        if changes_region(text_norm, corrected):
            return []
        return without_group_acronym_typos(text_norm, corrected, entity_ids, store)

    @override
    def warm(self) -> None:
        # The LARGE tier (admin2-5 / cities) is loaded on first use, because many
        # workloads never issue a LARGE-tier query. SMALL tier is cheap and warms
        # normally.
        if self._large_tier:
            return
        super().warm()

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        """Skip retrieval for degenerate inputs that should never match a geo
        entity (single letters, lowercase short alpha, ``#N/A``-style noise).

        When this is the LARGE-tier source, also skip if the query context
        declares only SMALL-group entity types.
        """
        if self._large_tier and _is_small_only_entity_types(ctx.context.entity_types):
            return []
        if stops_source(ctx, self.name):
            return []
        # Text and typo search handle hyphenated names of this shape. Fuzzy
        # matching would turn an unknown code into its country (us-ca would match USA).
        if SUBDIVISION_PATTERN.fullmatch(ctx.text_norm):
            return []
        return without_other_places(ctx, super().generate(ctx), source_name=self.name)
