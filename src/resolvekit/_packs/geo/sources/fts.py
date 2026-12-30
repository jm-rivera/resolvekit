"""Full-text search source for geo entities."""

import re
import time
from typing import override

from resolvekit._core.model import CandidateEvidence, GenerationContext
from resolvekit._packs.geo.sources._other_meanings import without_other_places
from resolvekit._packs.geo.sources._short_input import (
    short_input_blocked,
    stops_source,
)
from resolvekit._packs.geo.sources.query_shapes import (
    has_rep_word,
    is_geo_code_like_query,
    is_subdivision_code_query,
)
from resolvekit._shared.sources import FTSSource

_MIN_TRUNCATED_WORD_LENGTH = 3

# "Irl." and "Rus." are cut words. short_input_blocked() reads them as noise.
_ABBREVIATION = re.compile(r"[^\W\d_]{3}\.")

_PUNCTUATION = re.compile(r"[^\w\s'-]+")
_REP_FILLERS = frozenset({"rep", "of", "the"})


class GeoFTSSource(FTSSource):
    """Full-text search for geo entities using FTS5 BM25.

    Returns ranked candidates with normalized BM25 scores.
    """

    def __init__(self) -> None:
        super().__init__(
            name="geo_fts",
            min_query_length=2,  # Geo codes can be short
            # Uses default BM25ScoreTiers
        )

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        """Skip expensive FTS for obvious code-like inputs and degenerate
        short/noise inputs.
        """
        if not _is_abbreviation(ctx.query.raw_text) and stops_source(ctx, self.name):
            return []
        if is_geo_code_like_query(ctx.query.raw_text, ctx.text_norm):
            return []
        if is_subdivision_code_query(ctx.text_norm, ctx.store):
            return []
        return without_other_places(ctx, super().generate(ctx), source_name=self.name)

    @override
    def _retrieve(
        self, ctx: GenerationContext, text_norm: str
    ) -> list[tuple[str, float, int]]:
        if not _is_abbreviation(ctx.query.raw_text):
            return (
                super()._retrieve(ctx, text_norm)
                or _retrieve_republic(ctx, text_norm)
                or _retrieve_truncated(ctx, text_norm)
            )
        # Text search on a blocked input would match "Uni." to "Royaume-Uni".
        if _is_blocked(ctx):
            return _retrieve_abbreviated(ctx, text_norm)
        return super()._retrieve(ctx, text_norm) or _retrieve_abbreviated(
            ctx, text_norm
        )


def _is_blocked(ctx: GenerationContext) -> bool:
    return short_input_blocked(ctx.query.raw_text, ctx.text_norm, ctx.context)


def _is_abbreviation(raw_text: str) -> bool:
    """Return True for three letters and a period, capitalised, such as "Irl."."""
    word = raw_text.strip()
    return _ABBREVIATION.fullmatch(word) is not None and word[0].isupper()


def _retrieve_truncated(
    ctx: GenerationContext, text_norm: str
) -> list[tuple[str, float, int]]:
    """Find names whose last word was cut short, as in "Republic of Moza"."""
    words = text_norm.split()
    if len(words) < 2 or len(words[-1]) < _MIN_TRUNCATED_WORD_LENGTH:
        return []
    if _expired(ctx):
        return []
    limit = ctx.budget
    hits = ctx.store.search_prefix(text_norm, "name", limit)
    if not ctx.has_retrieval_scope and ctx.allowed_entity_ids is None:
        return hits
    # Few entities are allowed, so the first hits can leave all of them out.
    while (
        ctx.allowed_entity_ids is not None and len(hits) >= limit and not _expired(ctx)
    ):
        limit *= 4
        hits = ctx.store.search_prefix(text_norm, "name", limit)
    if len(hits) >= limit:
        ctx.mark_incomplete()
    eligible = set(ctx.retain_eligible([entity_id for entity_id, _, _ in hits]))
    kept = [(entity_id, score) for entity_id, score, _ in hits if entity_id in eligible]
    return [(entity_id, score, rank) for rank, (entity_id, score) in enumerate(kept, 1)]


def _retrieve_abbreviated(
    ctx: GenerationContext, text_norm: str
) -> list[tuple[str, float, int]]:
    """Find the entity with "irl" as its ISO code and as the start of a name.

    Requiring the code keeps out words such as "Tot." and "Uni.", which begin
    many unrelated names.
    """
    if _expired(ctx):
        return []
    letters = text_norm.rstrip(".")
    owners = ctx.retain_eligible(ctx.store.lookup_code("iso3", letters))
    entities = ctx.store.bulk_get_entities(owners[: ctx.budget])
    named = [
        entity_id
        for entity_id, entity in entities.items()
        if any(
            name.value_norm != letters and name.value_norm.startswith(letters)
            for name in entity.names
        )
    ]
    return [(entity_id, 0.0, rank) for rank, entity_id in enumerate(named, 1)]


def _retrieve_republic(
    ctx: GenerationContext, text_norm: str
) -> list[tuple[str, float, int]]:
    """Find "Mali Rep" as "Mali Republic".

    The other words must be a complete name of that entity, so "sales rep"
    and "union rep" find nothing.
    """
    if not has_rep_word(text_norm) or _expired(ctx):
        return []
    words = _PUNCTUATION.sub(" ", text_norm).split()
    name = " ".join(word for word in words if word not in _REP_FILLERS)
    if not name:
        return []
    owners = frozenset(ctx.retain_eligible(ctx.store.lookup_name_exact(name)))
    if not owners:
        return []
    return ctx.store._search_fulltext_for_ids(f"{name} republic", owners, ctx.budget)


def _expired(ctx: GenerationContext) -> bool:
    return ctx.deadline is not None and time.monotonic() >= ctx.deadline
