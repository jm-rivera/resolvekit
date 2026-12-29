"""Combine the answers of custom matchers with the merged built-in result.

The answers arrive already looked up. They are applied once, after every domain is
scored and merged, so they never reach a feature extractor or a scorer.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Final, NamedTuple

from resolvekit.core.engine.enrichment import (
    DESCRIBED_CANDIDATES,
    derive_parent_context,
)
from resolvekit.core.engine.interfaces import PipelineResult
from resolvekit.core.engine.tier_utils import MAX_RESULT_CANDIDATES, match_strength
from resolvekit.core.model import (
    Candidate,
    CandidateEvidence,
    CandidateSummary,
    EntityRecord,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
    RetrievalSummary,
    ScoreSummary,
)
from resolvekit.core.model.min_tier import winning_candidate
from resolvekit.core.model.result import CandidateEvidenceSummary

# The score of an answer that an exact matcher declares certain.
EXACT_ANSWER_SCORE: Final[float] = 0.95

# A suggestion scores below every exact answer.
MAX_SUGGESTION_SCORE: Final[float] = 0.89

# Most candidates that suggestions can add to a result.
_MAX_SUGGESTIONS: Final[int] = 5

type GetEntity = Callable[[str | None, str], EntityRecord | None]


class Owner(NamedTuple):
    """A record that has the text as its code or name."""

    pack_id: str
    entity_id: str
    tier: MatchTier


@dataclass(frozen=True, slots=True)
class StoredText:
    """What the selected exact matching finds for a text, after the row's filters.

    Attributes:
        owners: Every record that has the text as its name or code.
        hidden_code: Whether the text is a code whose owners are all filtered out.
    """

    owners: tuple[Owner, ...] = ()
    hidden_code: bool = False


@dataclass(frozen=True, slots=True)
class MatcherHit:
    """An entity that a custom matcher named, found in the loaded data.

    Attributes:
        matcher: The name of the matcher.
        pack_id: The domain that holds the entity.
        entity_id: The entity.
        field: How the matcher named it, such as ``"id"`` or ``"code.iso3"``.
        value: The ID, code or name it gave.
        score: The score it gave, or None for an exact matcher.
        accept_from: The matcher's threshold, or None for an exact matcher.
        outside: Whether the entity lies outside the domain or the types that
            detection gave a mention, so that it cannot be the link by itself.
        support: How many parts of the text the entity agrees with, or a negative
            number when the text contradicts it.
    """

    matcher: str
    pack_id: str
    entity_id: str
    field: str
    value: str
    score: float | None = None
    accept_from: float | None = None
    outside: bool = False
    support: int = 0

    @property
    def accepted(self) -> bool:
        """Whether this hit can become the result."""
        if self.support < 0:
            return False
        if self.score is None or self.accept_from is None:
            return True
        return self.score >= self.accept_from

    @property
    def confidence(self) -> float:
        if self.score is None:
            return EXACT_ANSWER_SCORE
        return min(self.score, MAX_SUGGESTION_SCORE)

    @property
    def tier(self) -> MatchTier:
        if self.score is not None:
            return MatchTier.SUGGESTED
        return MatchTier.EXACT_NAME if self.field == "name" else MatchTier.EXACT_CODE


@dataclass(frozen=True, slots=True)
class MatcherEvidence:
    """The answers for one row, looked up in the loaded data.

    Attributes:
        exact: Whether the answers come from exact matchers.
        stored: The owners of the text, read for exact answers only.
        hits: Every entity that passes the row's filters.
        unknown: Whether an exact answer, or a suggestion that reached its
            threshold, names an entity that no loaded domain holds.
        filtered: Whether the row's filters exclude an entity that such an answer
            names.
    """

    exact: bool
    stored: StoredText = StoredText()
    hits: tuple[MatcherHit, ...] = ()
    unknown: bool = False
    filtered: bool = False


def settle(
    built: PipelineResult, evidence: MatcherEvidence, *, get_entity: GetEntity
) -> PipelineResult:
    """Return the final decision for one row.

    Args:
        built: The merged result of the built-in matching, after the preferences
            between tied names. A match that such a preference chose counts as
            built in.
        evidence: The answers that apply to the row.
        get_entity: Reads a record by pack and entity ID.
    """
    result = built.result
    if result.status is ResolutionStatus.ERROR:
        return built
    hits = _best_hits(evidence.hits)
    decided = (_settle_exact if evidence.exact else _settle_suggestions)(
        result, evidence, hits, get_entity
    )
    settled = replace(
        built,
        result=decided,
        candidates=_with_evidence(built.candidates, hits, decided),
        pack_id=decided.pack_id if decided.is_resolved else built.pack_id,
    )
    settled._set_pack_normalizations(built._pack_normalizations)
    return settled


def apply_support(
    result: ResolutionResult, support: Mapping[str, int]
) -> ResolutionResult:
    """Apply what the text says about each candidate to an inexact result.

    A match that the text contradicts is refused. An ambiguous result becomes a match
    when one candidate agrees with more of the text than any other, and no candidate
    that is still possible scores higher. Contradicted candidates stay listed, after
    the others.
    """

    def supported(candidate: CandidateSummary) -> int:
        return support.get(candidate.entity_id, 0)

    possible = [c for c in result.candidates if supported(c) >= 0]
    refused = [c for c in result.candidates if supported(c) < 0]
    result = result.model_copy(update={"candidates": (*possible, *refused)})
    if result.is_resolved and result.entity_id is not None:
        if support.get(result.entity_id, 0) < 0:
            return _no_match(result, ReasonCode.CONTRADICTED)
        return result
    if (
        not result.is_ambiguous
        or ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons
    ):
        return result
    if not possible:
        return _no_match(result, ReasonCode.CONTRADICTED)
    best = max(possible, key=supported)
    if (
        supported(best) == 0
        or sum(supported(c) == supported(best) for c in possible) > 1
        or any((c.confidence or 0) > (best.confidence or 0) for c in possible)
    ):
        return result
    others = [c for c in result.candidates if c is not best]
    return _decision(
        result,
        ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id=best.entity_id,
            confidence=best.confidence,
            pack_id=best.pack_id,
            match_tier=best.match_tier,
            is_spelling_correction=best.is_spelling_correction,
            candidates=(best, *others),
            reasons=(ReasonCode.SUPPORTED,),
        ),
    )


def _best_hits(hits: Iterable[MatcherHit]) -> list[MatcherHit]:
    """Keep the strongest hit of each entity, best first.

    A score counts only against its own matcher's threshold, so a hit that
    reaches it comes before a higher score that does not.
    """
    ranked = sorted(
        hits,
        key=lambda hit: (
            not hit.accepted,
            -hit.support,
            -match_strength(hit.tier, corrected=False),
            -(hit.score or 0.0),
        ),
    )
    best: dict[str, MatcherHit] = {}
    for hit in ranked:
        best.setdefault(hit.entity_id, hit)
    return list(best.values())


def _settle_exact(
    result: ResolutionResult,
    evidence: MatcherEvidence,
    hits: list[MatcherHit],
    get_entity: GetEntity,
) -> ResolutionResult:
    owners = {owner.entity_id for owner in evidence.stored.owners}
    named = {hit.entity_id for hit in hits}
    if not named and not evidence.unknown:
        # The row's filters exclude every entity the matchers named.
        if owners:
            return result
        return _no_match(result, ReasonCode.FILTERED_BY_CONSTRAINT)
    if evidence.unknown and not named and not owners:
        return _no_match(result, ReasonCode.MATCHER_UNKNOWN_ENTITY)
    if (
        evidence.unknown
        or len(named) > 1
        or (owners and named.isdisjoint(owners))
        or hits[0].outside
    ):
        listed = {c.entity_id: c for c in result.candidates}
        rivals = [
            listed.get(owner.entity_id) or _owner_summary(owner, get_entity)
            for owner in evidence.stored.owners[:MAX_RESULT_CANDIDATES]
            if owner.entity_id not in named
        ]
        return _conflict(result, rivals, hits, get_entity)
    return _resolved(result, hits[0], ReasonCode.MATCHER_EXACT, get_entity)


def _settle_suggestions(
    result: ResolutionResult,
    evidence: MatcherEvidence,
    hits: list[MatcherHit],
    get_entity: GetEntity,
) -> ResolutionResult:
    accepted = [hit for hit in hits if hit.accepted]
    # The hits are sorted, so the first has the most support.
    accepted = [hit for hit in accepted if hit.support == accepted[0].support]
    if result.is_resolved and result.entity_id is not None:
        rivals = [hit for hit in accepted if hit.entity_id != result.entity_id]
        if rivals or evidence.unknown:
            winner = winning_candidate(result) or CandidateSummary(
                entity_id=result.entity_id,
                confidence=result.confidence,
                pack_id=result.pack_id,
                match_tier=result.match_tier,
                is_spelling_correction=result.is_spelling_correction,
            )
            others = [hit for hit in hits if hit.entity_id != result.entity_id]
            return _conflict(result, [winner], others, get_entity)
    elif result.status is ResolutionStatus.NO_MATCH:
        if accepted:
            if evidence.unknown or len(accepted) > 1 or accepted[0].outside:
                return _conflict(result, [], hits, get_entity)
            return _resolved(
                result, accepted[0], ReasonCode.MATCHER_SUGGESTION, get_entity
            )
        if evidence.unknown:
            result = _no_match(result, ReasonCode.MATCHER_UNKNOWN_ENTITY)
        elif evidence.filtered:
            result = _no_match(result, ReasonCode.FILTERED_BY_CONSTRAINT)
    candidates = _listing(result.candidates, hits, get_entity, most=_MAX_SUGGESTIONS)
    if candidates == result.candidates:
        return result
    result = result.model_copy(update={"candidates": candidates})
    result._candidate_preview_complete = False
    return result


def _resolved(
    result: ResolutionResult,
    hit: MatcherHit,
    reason: ReasonCode,
    get_entity: GetEntity,
) -> ResolutionResult:
    confidence = hit.confidence
    if result.is_resolved and result.entity_id == hit.entity_id:
        # The built-in match agrees, so its evidence can only add confidence.
        confidence = max(confidence, result.confidence or 0.0)
    winner = _summary(hit, get_entity).model_copy(update={"confidence": confidence})
    others = tuple(c for c in result.candidates if c.entity_id != hit.entity_id)
    return _decision(
        result,
        ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id=hit.entity_id,
            confidence=confidence,
            pack_id=hit.pack_id,
            match_tier=hit.tier,
            candidates=(winner, *others)[:MAX_RESULT_CANDIDATES],
            reasons=(reason,),
        ),
    )


def _conflict(
    result: ResolutionResult,
    rivals: list[CandidateSummary],
    hits: list[MatcherHit],
    get_entity: GetEntity,
) -> ResolutionResult:
    """Report the built-in rivals and the matchers' answers as ambiguous."""
    candidates = _listing(
        tuple(rivals), hits, get_entity, most=MAX_RESULT_CANDIDATES - bool(rivals)
    )
    leading = max(
        candidates,
        key=lambda c: match_strength(c.match_tier, corrected=c.is_spelling_correction),
    )
    packs = {c.pack_id for c in candidates}
    described = [_with_parent(c, get_entity) for c in candidates[:DESCRIBED_CANDIDATES]]
    return _decision(
        result,
        ResolutionResult(
            status=ResolutionStatus.AMBIGUOUS,
            pack_id=packs.pop() if len(packs) == 1 else None,
            match_tier=leading.match_tier,
            is_spelling_correction=leading.is_spelling_correction,
            candidates=(*described, *candidates[DESCRIBED_CANDIDATES:]),
            reasons=(ReasonCode.MATCHER_CONFLICT,),
        ),
    )


def _no_match(result: ResolutionResult, reason: ReasonCode) -> ResolutionResult:
    """Report no match, with the built-in guesses as candidates."""
    return _decision(
        result,
        ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            candidates=result.candidates,
            reasons=(reason,),
        ),
    )


def _decision(built: ResolutionResult, decided: ResolutionResult) -> ResolutionResult:
    decided._pack_failures = built._pack_failures
    return decided


def _listing(
    kept: tuple[CandidateSummary, ...],
    hits: list[MatcherHit],
    get_entity: GetEntity,
    *,
    most: int,
) -> tuple[CandidateSummary, ...]:
    """Add up to *most* hits that *kept* does not list, making room if needed."""
    listed = {c.entity_id for c in kept}
    new = [hit for hit in hits if hit.entity_id not in listed]
    added = [_summary(hit, get_entity) for hit in new[:most]]
    return (*kept[: MAX_RESULT_CANDIDATES - len(added)], *added)


def _summary(hit: MatcherHit, get_entity: GetEntity) -> CandidateSummary:
    owner = Owner(hit.pack_id, hit.entity_id, hit.tier)
    return _owner_summary(owner, get_entity).model_copy(
        update={
            "confidence": hit.confidence,
            "top_evidence": (
                CandidateEvidenceSummary(
                    source_name=hit.matcher,
                    matched_field=hit.field,
                    matched_value=hit.value,
                ),
            ),
        }
    )


def _owner_summary(owner: Owner, get_entity: GetEntity) -> CandidateSummary:
    entity = get_entity(owner.pack_id, owner.entity_id)
    return CandidateSummary(
        entity_id=owner.entity_id,
        pack_id=owner.pack_id,
        canonical_name=entity.canonical_name if entity is not None else None,
        entity_type=entity.entity_type if entity is not None else None,
        match_tier=owner.tier,
    )


def _with_parent(
    candidate: CandidateSummary, get_entity: GetEntity
) -> CandidateSummary:
    """Add the parent that tells namesakes apart."""
    if candidate.parent_name is not None or candidate.parent_country is not None:
        return candidate
    entity = get_entity(candidate.pack_id, candidate.entity_id)
    if entity is None:
        return candidate
    name, country = derive_parent_context(entity, lambda eid: get_entity(None, eid))
    return candidate.model_copy(update={"parent_name": name, "parent_country": country})


def _with_evidence(
    candidates: list[Candidate] | None,
    hits: list[MatcherHit],
    decided: ResolutionResult,
) -> list[Candidate] | None:
    """Add each hit to the full candidates, where explanations read it."""
    if not hits:
        return candidates
    full = list(candidates or ())
    for hit in hits:
        evidence = CandidateEvidence(
            entity_id=hit.entity_id,
            source_name=hit.matcher,
            raw_score=EXACT_ANSWER_SCORE if hit.score is None else hit.score,
            matched_field=hit.field,
            matched_value=hit.value,
            match_tier=hit.tier,
        )
        retrieval = RetrievalSummary(
            best_source=hit.matcher, best_raw_score=evidence.raw_score
        )
        won = decided.entity_id == hit.entity_id and decided.match_tier is hit.tier
        confidence = (won and decided.confidence) or hit.confidence
        scores = ScoreSummary(raw_score=confidence, calibrated_score=confidence)
        known = next((c for c in full if c.entity_id == hit.entity_id), None)
        if known is None:
            found = Candidate(
                entity_id=hit.entity_id,
                sources=[evidence],
                retrieval=retrieval,
                scores=scores,
            )
            found._set_origin_pack_id(hit.pack_id)
            full.append(found)
            continue
        known.sources = [evidence, *known.sources]
        if won:
            known.retrieval = retrieval
            known.scores = scores
    return full
