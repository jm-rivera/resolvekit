"""Exact name source for geo entities."""

from collections.abc import Mapping, Sequence
from typing import override

from rapidfuzz.distance import OSA

from resolvekit.core.engine import CandidateSource
from resolvekit.core.engine.tier_utils import SPELLING_EDITS_SIGNAL
from resolvekit.core.explain.helpers import emit_candidate_evidence
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
)
from resolvekit.core.util.normalization import straighten_punctuation
from resolvekit.packs.geo._specificity import geo_candidate_ordering_key
from resolvekit.packs.geo.constraints.redirects import name_redirects, prefer_active
from resolvekit.packs.geo.constraints.type_constraint import GeoTypeConstraint
from resolvekit.packs.geo.sources._short_input import short_input_blocked
from resolvekit.shared.sources.short_input import is_degenerate_token


class GeoExactNameSource(CandidateSource):
    """Exact name lookup for geo entities.

    Searches canonical names and high-quality aliases.
    Returns the highest score (1.0) for exact canonical matches.
    """

    tier = MatchTier.EXACT_NAME

    @property
    def name(self) -> str:
        return "geo_exact_name"

    @override
    def should_stop(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Stop when one entity owns the name.

        Names such as "Saint Martin" have several owners, and later sources help
        to separate them.
        """
        return len(found) == 1

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        # Gating canonical names and aliases together prevents canonical
        # matches from hiding alias matches.
        gated = short_input_blocked(ctx.query.raw_text, ctx.text_norm, ctx.context)
        if gated and not names_short_place(ctx):
            emit_candidate_evidence(
                ctx.trace, self.name, (), query=ctx.text_norm, reason="short_input"
            )
            return []
        return evidence_for_names(ctx, [ctx.text_norm], source_name=self.name)


def names_short_place(ctx: GenerationContext) -> bool:
    """Whether the caller's scope lets a two or three letter text name a place.

    A local tier and a parent distinguish short place names such as Ndu from
    unscoped code-like text.
    """
    raw = ctx.query.raw_text
    return bool(
        ctx.context.parent_ids
        and ctx.context.entity_types
        and any(
            t.startswith("geo.admin") or t == "geo.city"
            for t in ctx.context.entity_types
        )
        and 2 <= len(raw.strip()) <= 3
        and raw.strip().isalpha()
        and not is_degenerate_token(raw)
    )


def evidence_for_names(
    ctx: GenerationContext, names: Sequence[str], *, source_name: str
) -> list[CandidateEvidence]:
    """Return exact-name evidence for the eligible owners of stored *names*.

    A name that differs from the query carries its edit distance, which marks
    the match as a spelling correction. The form of an apostrophe or dash is no
    difference.
    """
    # 1. Merge canonical + alias by entity_id; canonical wins on collision.
    merged: dict[str, tuple[float, str, str]] = {}
    for name in names:
        for eid in ctx.store.lookup_name_exact(name, name_kinds={"canonical"}):
            merged.setdefault(eid, (1.0, "name.canonical", name))
    for name in names:
        for eid in ctx.store.lookup_name_exact(
            name, name_kinds={"alias", "endonym", "exonym"}
        ):
            merged.setdefault(eid, (0.95, "name.alias", name))

    eligible = ctx.retain_eligible(merged)
    if not eligible:
        emit_candidate_evidence(ctx.trace, source_name, (), query=ctx.text_norm)
        return []

    # 2. Hydrate via the LRU-cached get_entity. Tiny id sets; warms the cache
    #    the downstream GeoFeatureExtractor reads from.
    records = {eid: ctx.store.get_entity(eid) for eid in eligible}

    # Prefer the active owner only when both IDs match this exact name.
    # Retain ID/code access, partial installs and explicitly scoped lookups.
    scope = ctx.context
    if len(eligible) > 1 and prefer_active(scope):
        redirects = name_redirects()
        allowed = (
            GeoTypeConstraint().acceptable_types(scope.entity_types)
            if scope.entity_types
            else None
        )

        def superseded(eid: str) -> bool:
            active = records.get(redirects.get(eid, ""))
            return active is not None and (not allowed or active.entity_type in allowed)

        eligible = [eid for eid in eligible if not superseded(eid)]

    # 3. Sort the id set before the budget cap. Type-specificity first:
    #    geo.country (rank 0) precedes admin/city (rank 99) regardless of
    #    name_kind or how many same-name owners collide. This ensures
    #    high-specificity entities survive the budget cutoff.
    def sort_key(eid: str) -> tuple[int, int, float, str]:
        _score, matched_field, _name = merged[eid]
        rec = records.get(eid)
        spec = geo_candidate_ordering_key(rec.entity_type) if rec is not None else None
        type_rank = 99 if spec is None else spec
        name_kind_rank = 0 if matched_field == "name.canonical" else 1
        # Mirror extractor.py prominence coercion: only use the value when
        # it's a real number; malformed/None falls back to the neutral 0.5.
        prom_raw = rec.attributes.get("prominence") if rec is not None else None
        prom = float(prom_raw) if isinstance(prom_raw, int | float) else 0.5
        return (
            type_rank,
            name_kind_rank,
            -prom,
            eid,
        )  # eid = deterministic tiebreak

    ordered = sorted(eligible, key=sort_key)

    # 4. Cap after ranking, then build evidence with post-cap rank. The cut
    #    hides a possible winner only when it falls among owners that tie
    #    the leader on everything but the ID.
    if (
        len(ordered) > ctx.budget
        and sort_key(ordered[ctx.budget])[:-1] == sort_key(ordered[0])[:-1]
    ):
        ctx.mark_incomplete()
    evidence: list[CandidateEvidence] = []
    for i, eid in enumerate(ordered[: ctx.budget]):
        raw_score, matched_field, name = merged[eid]
        distance = OSA.distance(ctx.text_norm, name, processor=straighten_punctuation)
        evidence.append(
            CandidateEvidence(
                entity_id=eid,
                source_name=source_name,
                raw_score=raw_score,
                rank=i + 1,
                matched_field=matched_field,
                matched_value=name,
                signals={SPELLING_EDITS_SIGNAL: float(distance)} if distance else {},
                match_tier=MatchTier.EXACT_NAME,
            )
        )

    emit_candidate_evidence(
        ctx.trace,
        source_name,
        evidence,
        query=ctx.text_norm,
    )

    return evidence
