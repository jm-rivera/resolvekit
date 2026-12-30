"""Shared full-text search source implementation.

Uses FTS5 BM25 for ranked candidate retrieval.
"""

import re
import time
from collections.abc import Iterable
from dataclasses import dataclass

from resolvekit._core.engine import CandidateSource
from resolvekit._core.engine.name_lookup import name_keys
from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
)
from resolvekit._shared.sources.short_input import emit_short_input

_EDGE_PUNCTUATION = re.compile(r"^[\W_]+|[\W_]+$")


@dataclass(frozen=True)
class BM25ScoreTiers:
    """Configuration for BM25 score normalization based on rank.

    Higher ranks (closer to 1) get higher scores.
    """

    rank_1: float = 0.85
    rank_2_3: float = 0.75
    rank_4_10: float = 0.65
    rank_11_20: float = 0.55
    default: float = 0.45

    def score_for_rank(self, rank: int) -> float:
        """Get normalized score for a given rank position."""
        if rank == 1:
            return self.rank_1
        elif rank <= 3:
            return self.rank_2_3
        elif rank <= 10:
            return self.rank_4_10
        elif rank <= 20:
            return self.rank_11_20
        else:
            return self.default


def retrieve_fulltext(
    ctx: GenerationContext, text_norm: str
) -> list[tuple[str, float, int]]:
    """Share the scoped phrase/AND fallback between exact and corrected queries."""
    if ctx.allowed_entity_ids is not None:
        return ctx.store._search_fulltext_for_ids(
            text_norm,
            frozenset(ctx.retain_eligible(ctx.allowed_entity_ids)),
            ctx.budget,
        )
    if not ctx.has_retrieval_scope:
        return ctx.store.search_fulltext(text_norm, limit=ctx.budget)
    results, complete = ctx.store._search_fulltext_in_scope(
        text_norm, ctx.budget, ctx.retain_eligible, deadline=ctx.deadline
    )
    if not complete:
        ctx.mark_incomplete()
    return results


def retrieve_first(
    ctx: GenerationContext, texts: Iterable[str]
) -> list[tuple[str, float, int]]:
    """Return the hits of the first of *texts* that has any."""
    return next(filter(None, (retrieve_fulltext(ctx, text) for text in texts)), [])


def _may_identify(word: str, typed: str) -> bool:
    """Tell a code or acronym from an ordinary word before paying for lookups.

    A lone letter or a number is too common to identify anything, and a word
    longer than an ISO code must be in capitals or brackets: "NATO", "(Nato)".
    """
    if len(word) < 2 or word.isdigit():
        return False
    return len(word) <= 3 or typed.isupper() or typed.startswith(("(", "["))


def retrieve_labelled(
    ctx: GenerationContext, text_norm: str
) -> list[tuple[str, float, int]]:
    """Find entities labelled with their own code or acronym, as in "France (FRA)".

    The first or last word must be an exact code or name of an entity, and the
    other words must match a name of that same entity.
    """
    words = [w for raw in text_norm.split() if (w := _EDGE_PUNCTUATION.sub("", raw))]
    if len(words) < 2:
        return []
    raw_text = ctx.query.raw_text
    raw_words = raw_text.split() or [""]
    if raw_text.islower():
        raw_words = [word.upper() for word in raw_words]
    found: dict[str, float] = {}
    for identifier, typed, rest in (
        (words[-1], raw_words[-1], " ".join(words[:-1])),
        (words[0], raw_words[0], " ".join(words[1:])),
    ):
        if not _may_identify(identifier, typed):
            continue
        if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
            break
        owners = {eid for eid, _ in ctx.store.lookup_code_any(identifier)}
        owners.update(ctx.store.lookup_name_exact(identifier))
        if not owners:
            continue
        # "Ireland (GBR)" names two entities, even though the United Kingdom has
        # a name containing "Ireland".
        if named := ctx.store.lookup_name_exact(rest):
            owners.intersection_update(named)
        eligible = frozenset(ctx.retain_eligible(sorted(owners)))
        for entity_id, score, _ in ctx.store._search_fulltext_for_ids(
            rest, eligible, ctx.budget
        ):
            found.setdefault(entity_id, score)
    return [
        (entity_id, score, rank)
        for rank, (entity_id, score) in enumerate(list(found.items())[: ctx.budget], 1)
    ]


class FTSSource(CandidateSource):
    """Full-text search source using FTS5 BM25.

    Configurable parameters:
    - name: Source name for tracing
    - min_query_length: Minimum query length to search (skip codes)
    - score_tiers: BM25 score normalization configuration
    """

    tier = MatchTier.FTS

    def __init__(
        self,
        name: str,
        min_query_length: int = 2,
        score_tiers: BM25ScoreTiers | None = None,
    ):
        """Create an FTS source.

        Args:
            name: Unique name for this source (e.g., "org_fts", "geo_fts")
            min_query_length: Minimum query length to process (default: 2)
            score_tiers: Score tier configuration (default: standard tiers)
        """
        self._name = name
        self._min_query_length = min_query_length
        self._score_tiers = score_tiers or BM25ScoreTiers()

    @property
    def name(self) -> str:
        return self._name

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        """Generate FTS candidates for the query.

        Deadline checks are cooperative and occur before the store call, not
        within it. A blocking C-level FTS lookup cannot be preempted mid-call.
        """
        deadline = ctx.deadline
        if deadline is not None and time.monotonic() >= deadline:
            return []

        text_norm = ctx.text_norm

        # Skip very short queries (likely codes handled elsewhere)
        if len(text_norm) < self._min_query_length:
            emit_short_input(ctx, self.name)
            return []

        results = self._retrieve(ctx, text_norm)

        evidence: list[CandidateEvidence] = []
        for entity_id, bm25_score, rank in results:
            normalized_score = self._score_tiers.score_for_rank(rank)

            evidence.append(
                CandidateEvidence(
                    entity_id=entity_id,
                    source_name=self.name,
                    raw_score=normalized_score,
                    rank=rank,
                    matched_field="fts",
                    matched_value=text_norm,
                    signals={"bm25_raw": bm25_score},
                    match_tier=self.tier,
                )
            )

        emit_candidate_evidence(
            ctx.trace,
            self.name,
            evidence,
            query=text_norm,
        )

        return evidence

    def _retrieve(
        self, ctx: GenerationContext, text_norm: str
    ) -> list[tuple[str, float, int]]:
        """Return ``(entity_id, bm25_score, rank)`` hits for the query.

        The index splits "u.s. census bureau" at its full stops, so it does not hold
        the word "us" that a normalizer without punctuation makes of them.
        """
        return retrieve_first(ctx, name_keys(ctx.query)) or retrieve_labelled(
            ctx, text_norm
        )
