"""Shared fuzzy matching source implementation.

Uses edit distance and token similarity to rerank existing candidates.
"""

import time

from rapidfuzz import fuzz

from resolvekit._core.engine import CandidateSource, SourcePhase
from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.model import (
    CandidateEvidence,
    EntityRecord,
    GenerationContext,
    MatchTier,
)
from resolvekit._core.store.name_index import WHOLE_NAME, writes_whole_name


class FuzzySource(CandidateSource):
    """Rerank existing candidates by fuzzy similarity.

    Combines edit distance similarity (characters) and token set ratio (words,
    whatever their order). It only reranks candidates from other sources.
    """

    tier = MatchTier.FUZZY
    phase = SourcePhase.RERANK

    def __init__(
        self,
        name: str,
        edit_weight: float = 0.5,
        token_weight: float = 0.5,
    ):
        """Create a fuzzy source.

        Args:
            name: Unique name for this source
            edit_weight: Weight for edit distance similarity
            token_weight: Weight for token set ratio

        Note:
            - Org sources use (0.4, 0.6), which tolerates word order.
            - Geo sources use (0.6, 0.4), which favours character similarity.
        """
        self._name = name
        self._edit_weight = edit_weight
        self._token_weight = token_weight

    @property
    def name(self) -> str:
        return self._name

    def _fetch(
        self, ctx: GenerationContext, entity_ids: list[str]
    ) -> dict[str, EntityRecord]:
        """Load the records to score. Subclasses may use a cheaper lookup."""
        return ctx.store.bulk_get_entities(entity_ids)

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        """Generate fuzzy evidence for existing candidates.

        Deadline checks are cooperative and occur between candidate
        iterations, not within a single rapidfuzz call.
        """
        if not ctx.existing_candidates:
            return []

        deadline = ctx.deadline
        if deadline is not None and time.monotonic() >= deadline:
            return []
        text_norm = ctx.text_norm
        evidence: list[CandidateEvidence] = []

        candidates = ctx.existing_candidates[: ctx.budget]
        entities = self._fetch(ctx, [c.entity_id for c in candidates])

        for i, candidate in enumerate(candidates):
            if i % 4 == 0 and deadline is not None and time.monotonic() >= deadline:
                break
            entity = entities.get(candidate.entity_id)
            if not entity:
                continue

            # Words that a whole name shares with the text prove nothing.
            all_name_norms = list(
                dict.fromkeys(
                    [
                        entity.canonical_name_norm,
                        *(
                            name.value_norm
                            for name in entity.names
                            if name.kind != WHOLE_NAME
                            or writes_whole_name(text_norm, name.value_norm)
                        ),
                    ]
                )
            )
            # Only an identical name scores 1.0 on both measures.
            if text_norm in all_name_norms and self._edit_weight > 0:
                all_name_norms = [text_norm]

            best_combined = -1.0
            best_edit_sim = 0.0
            best_token_sim = 0.0
            best_name_norm = entity.canonical_name_norm

            for name_norm in all_name_norms:
                edit_sim = fuzz.ratio(text_norm, name_norm) / 100.0
                token_sim = fuzz.token_set_ratio(text_norm, name_norm) / 100.0
                combined = (self._edit_weight * edit_sim) + (
                    self._token_weight * token_sim
                )
                if combined > best_combined:
                    best_combined = combined
                    best_edit_sim = edit_sim
                    best_token_sim = token_sim
                    best_name_norm = name_norm

            evidence.append(
                CandidateEvidence(
                    entity_id=candidate.entity_id,
                    source_name=self.name,
                    raw_score=best_combined,
                    rank=len(evidence) + 1,
                    matched_field="fuzzy",
                    matched_value=best_name_norm,
                    signals={
                        "fuzzy_edit_sim": best_edit_sim,
                        "fuzzy_token_sim": best_token_sim,
                    },
                    match_tier=self.tier,
                )
            )

        emit_candidate_evidence(
            ctx.trace,
            self.name,
            evidence,
        )

        return evidence
