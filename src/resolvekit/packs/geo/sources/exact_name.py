"""Exact name source for geo entities."""

from collections.abc import Mapping, Sequence
from typing import override

from resolvekit.core.engine import CandidateSource
from resolvekit.core.explain.helpers import emit_candidate_evidence
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
)
from resolvekit.packs.geo._specificity import geo_candidate_ordering_key
from resolvekit.packs.geo.constraints.redirects import name_redirects, prefer_active
from resolvekit.packs.geo.constraints.type_constraint import GeoTypeConstraint
from resolvekit.packs.geo.sources._short_input import (
    is_degenerate_token,
    short_input_blocked,
)


class GeoExactNameSource(CandidateSource):
    """Exact name lookup for geo entities.

    Searches canonical names and high-quality aliases.
    Returns high confidence (1.0) for exact canonical matches.
    """

    tier = MatchTier.EXACT_NAME

    @property
    def name(self) -> str:
        return "geo_exact_name"

    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "geo"

    @override
    def should_stop(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Stop when one entity owns the name.

        Names such as "Saint Martin" have several owners, and later sources help
        to separate them.
        """
        return len(found) == 1

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        text_norm = ctx.text_norm
        raw_text = ctx.query.raw_text

        # Evaluate the short-input gate exactly once — both lookups share
        # this single boolean. Gating both paths together prevents canonical
        # matches from hiding alias matches.
        gated = short_input_blocked(raw_text, text_norm, ctx.context)
        # A caller supplying a local tier and a parent can distinguish
        # short place names such as Ndu from unscoped code-like text.
        if (
            gated
            and ctx.context.parent_ids
            and ctx.context.entity_types
            and any(
                t.startswith("geo.admin") or t == "geo.city"
                for t in ctx.context.entity_types
            )
            and 2 <= len(raw_text.strip()) <= 3
            and raw_text.strip().isalpha()
            and not is_degenerate_token(raw_text)
        ):
            gated = False

        # 1. Merge canonical + alias by entity_id; canonical wins on collision.
        #    dict[entity_id -> (name_kind, raw_score, matched_field)]
        merged: dict[str, tuple[str, float, str]] = {}
        if not gated:
            for eid in ctx.store.lookup_name_exact(text_norm, name_kinds={"canonical"}):
                merged[eid] = ("canonical", 1.0, "name.canonical")
            for eid in ctx.store.lookup_name_exact(
                text_norm, name_kinds={"alias", "endonym", "exonym"}
            ):
                if eid not in merged:  # canonical wins collision
                    merged[eid] = ("alias", 0.95, "name.alias")

        eligible = ctx.retain_eligible(merged)
        if not eligible:
            emit_candidate_evidence(ctx.trace, self.name, (), query=text_norm)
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
                return active is not None and (
                    not allowed or active.entity_type in allowed
                )

            eligible = [eid for eid in eligible if not superseded(eid)]

        # 3. Sort the id set BEFORE the budget cap. Type-specificity first:
        #    geo.country (rank 0) precedes admin/city (rank 99) regardless of
        #    name_kind or how many same-name owners collide. This ensures
        #    high-specificity entities survive the budget cutoff.
        def sort_key(eid: str) -> tuple[int, int, float, str]:
            name_kind, _score, _field = merged[eid]
            rec = records.get(eid)
            spec = (
                geo_candidate_ordering_key(rec.entity_type) if rec is not None else None
            )
            type_rank = 99 if spec is None else spec
            name_kind_rank = 0 if name_kind == "canonical" else 1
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

        # 4. Cap AFTER ranking, then build evidence with post-cap rank. The cut
        #    hides a possible winner only when it falls among owners that tie
        #    the leader on everything but the ID.
        if (
            len(ordered) > ctx.budget
            and sort_key(ordered[ctx.budget])[:-1] == sort_key(ordered[0])[:-1]
        ):
            ctx.mark_incomplete()
        evidence: list[CandidateEvidence] = []
        for i, eid in enumerate(ordered[: ctx.budget]):
            _name_kind, raw_score, matched_field = merged[eid]
            evidence.append(
                CandidateEvidence(
                    entity_id=eid,
                    source_name=self.name,
                    raw_score=raw_score,
                    rank=i + 1,
                    matched_field=matched_field,
                    matched_value=text_norm,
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
