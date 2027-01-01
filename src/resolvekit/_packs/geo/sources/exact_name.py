"""Exact name source for geo entities."""

from collections.abc import Mapping, Sequence
from typing import Final, override

from rapidfuzz.distance import OSA

from resolvekit._core.engine import CandidateSource
from resolvekit._core.engine.tier_utils import SPELLING_EDITS_SIGNAL
from resolvekit._core.entity_types import has_type
from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.linking.containment import AREA_TYPES, COUNTRY_TYPE
from resolvekit._core.linking.record_links import follow_successors
from resolvekit._core.model import (
    CandidateEvidence,
    EntityRecord,
    GenerationContext,
    MatchTier,
)
from resolvekit._core.store.name_index import WHOLE_NAME
from resolvekit._core.util.normalization import straighten_punctuation
from resolvekit._packs._places import BODY_TYPES
from resolvekit._packs.geo._specificity import geo_candidate_ordering_key
from resolvekit._packs.geo.constraints.redirects import name_redirects, prefer_active
from resolvekit._packs.geo.constraints.type_constraint import GeoTypeConstraint
from resolvekit._packs.geo.sources._short_input import (
    names_owner_by_olympic_code,
    stops_exact_source,
)
from resolvekit._shared.sources.exact_name import owners_of_names
from resolvekit._shared.sources.short_input import is_degenerate_token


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
        if not names_short_place(ctx) and stops_exact_source(ctx, self.name):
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
    merged = {
        entity_id: match
        for entity_id, match in owners_of_names(ctx.store, names).items()
        if not names_owner_by_olympic_code(entity_id, match[2], ctx.store)
    }

    # 2. Give the name to the successor of a closed state, such as "Yugoslavia" in 1998.
    merged = _follow_successors(ctx, merged)

    eligible = ctx.retain_eligible(merged)
    if not eligible:
        if merged and _admits_only_bodies(ctx):
            ctx._mark_name_out_of_scope()
        emit_candidate_evidence(ctx.trace, source_name, (), query=ctx.text_norm)
        return []

    # 3. Hydrate via the LRU-cached get_entity. Tiny id sets; warms the cache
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

    if len(eligible) > 1:
        named_after = _areas_named_after_a_place(ctx, eligible, merged, records)
        others = [eid for eid in eligible if eid not in named_after]
        # With several places left, the area may still be the one that is meant.
        if len(others) == 1:
            eligible = others

    # 4. Sort the id set before the budget cap. Type-specificity first:
    #    geo.country (rank 0) precedes admin/city (rank 99) regardless of
    #    name_kind or how many same-name owners collide. This ensures
    #    high-specificity entities survive the budget cutoff.
    def sort_key(eid: str) -> tuple[int, int, float, str]:
        _score, matched_field, _name = merged[eid]
        rec = records.get(eid)
        spec = geo_candidate_ordering_key(rec.entity_type) if rec is not None else None
        type_rank = 99 if spec is None else spec
        name_kind_rank = 0 if matched_field == "name.canonical" else 1
        prom = 0.5 if rec is None or rec.prominence is None else rec.prominence
        return (
            type_rank,
            name_kind_rank,
            -prom,
            eid,
        )  # eid = deterministic tiebreak

    ordered = sorted(eligible, key=sort_key)

    # 5. Cap after ranking, then build evidence with post-cap rank. The cut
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


# Share of the prominence of an area that a place in it needs to have its name first.
_NEARLY: Final = 2 / 3


def _areas_named_after_a_place(
    ctx: GenerationContext,
    eligible: Sequence[str],
    matches: Mapping[str, tuple[float, str, str]],
    records: Mapping[str, EntityRecord | None],
) -> set[str]:
    """Return the areas that have the name only as an alias, around its main owner.

    "Lviv" is the city and also short for Lviv Oblast, which contains it. Without the
    city in the scope of the call, the name is the oblast. The place must be nearly as
    well known as the area: "Kogi" is the state in Nigeria before a district in it.
    """
    types = {eid: record.entity_type for eid, record in records.items() if record}
    known = {eid: record.prominence or 0.0 for eid, record in records.items() if record}
    aliased = {
        eid
        for eid in eligible
        if matches[eid][1] != "name.canonical"
        and types.get(eid) in AREA_TYPES - {COUNTRY_TYPE}
    }
    if not aliased:
        return aliased
    found: set[str] = set()
    for owner in eligible:
        if matches[owner][1] != "name.canonical" or not known.get(owner):
            continue
        seen = {owner}
        level = seen
        while level:
            level = {
                parent
                for place in level
                for parent in ctx.store.get_relations(place, "contained_in")
            } - seen
            seen = seen | level
        found |= {eid for eid in aliased & seen if known[owner] >= _NEARLY * known[eid]}
    return found


def _admits_only_bodies(ctx: GenerationContext) -> bool:
    """Whether the caller's scope has bodies such as the UN and no place.

    "Eastern and Southern Africa" is then no part of the name of COMESA. In a scope of
    places, part of a name can still be right: "Svalbard and Jan Mayen Islands" is a
    country and part of the name of an area.
    """
    if ctx.context.entity_types:
        types = GeoTypeConstraint().acceptable_types(ctx.context.entity_types)
    elif ctx.allowed_entity_ids is not None:
        types = set(ctx.store.entity_types_by_id(set(ctx.allowed_entity_ids)).values())
    else:
        return False
    # A type of the domain org, such as org.institution, admits no place.
    own = {name for name in types if not has_type(name, frozenset({"org"}))}
    return bool(own) and own <= BODY_TYPES


def _follow_successors(
    ctx: GenerationContext, owners: dict[str, tuple[float, str, str]]
) -> dict[str, tuple[float, str, str]]:
    """Replace each owner that had closed by the date with its successor.

    A whole name, such as "Former Yugoslavia", stays with the state that it was given to.
    """
    if ctx.context.as_of is None:
        return owners
    found: dict[str, tuple[float, str, str]] = {}
    for eid, match in owners.items():
        if eid in ctx.store.lookup_name_exact(match[2], name_kinds={WHOLE_NAME}):
            named = [eid]
        else:
            named = follow_successors([eid], store=ctx.store, as_of=ctx.context.as_of)
        found.update((owner, match) for owner in named if owner not in found)
    return found
