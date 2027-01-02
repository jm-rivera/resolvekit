"""Combine the answers of custom capabilities with the merged built-in result.

The answers arrive already looked up. They are applied once, after every domain is
matched and merged, so they do not change how names are compared.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Final, NamedTuple

from resolvekit._core.engine.enrichment import derive_parent_context
from resolvekit._core.engine.interfaces import PipelineResult
from resolvekit._core.engine.tier_utils import (
    EXACT_TIERS,
    MAX_RESULT_CANDIDATES,
    match_strength,
)
from resolvekit._core.model import (
    Candidate,
    CandidateEvidence,
    CandidateSummary,
    EntityRecord,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
    ScoreSummary,
)
from resolvekit._core.model.capability_answers import Reranking
from resolvekit._core.model.min_tier import winning_candidate
from resolvekit._core.model.result import LISTED_CANDIDATES, CandidateEvidenceSummary

# The score of an answer from match(), which is certain.
EXACT_ANSWER_SCORE: Final[float] = 0.95

# A suggestion scores below every exact answer.
MAX_SUGGESTION_SCORE: Final[float] = 0.89

# Most candidates that suggestions can add to a result.
_MAX_SUGGESTIONS: Final[int] = 5

_NOTHING: Final = ResolutionResult(
    status=ResolutionStatus.NO_MATCH, reasons=(ReasonCode.CAPABILITY_REJECTED,)
)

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
class CapabilityHit:
    """An entity that a custom capability named, found in the loaded data.

    Attributes:
        capability: The name of the capability.
        pack_id: The domain that holds the entity.
        entity_id: The entity.
        field: How the capability named it, such as ``"id"`` or ``"code.iso3"``.
        value: The ID, code or name it gave.
        score: The score it gave, or None for an answer of match().
        accepted: Whether the hit can become the result.
        outside: Whether the entity lies outside the domain or the types that
            detection gave a mention, so that it cannot be the link by itself.
    """

    capability: str
    pack_id: str
    entity_id: str
    field: str
    value: str
    score: float | None = None
    accepted: bool = True
    outside: bool = False

    @property
    def reported_score(self) -> float:
        if self.score is None:
            return EXACT_ANSWER_SCORE
        return min(self.score, MAX_SUGGESTION_SCORE)

    @property
    def tier(self) -> MatchTier:
        if self.score is not None:
            return MatchTier.SUGGESTED
        return MatchTier.EXACT_NAME if self.field == "name" else MatchTier.EXACT_CODE


@dataclass(frozen=True, slots=True)
class CapabilityEvidence:
    """The answers for one row, looked up in the loaded data.

    Attributes:
        exact: Whether the answers come from match().
        stored: The owners of the text, read for exact answers only.
        hits: Every entity that passes the row's filters.
        unknown: Whether an exact answer, or an accepted suggestion, names an entity
            that no loaded domain holds.
        filtered: Whether the row's filters exclude an entity that such an answer
            names.
        rejected_domains: The domains in which a match() rejected the text.
        some_rejected: Whether the row may match one of them. The built-in result
            leaves them out, unless ``all_rejected`` is set.
        all_rejected: Whether the row may match no other domain.
    """

    exact: bool
    stored: StoredText = StoredText()
    hits: tuple[CapabilityHit, ...] = ()
    unknown: bool = False
    filtered: bool = False
    rejected_domains: frozenset[str] = frozenset()
    some_rejected: bool = False
    all_rejected: bool = False


def settle(
    built: PipelineResult, evidence: CapabilityEvidence, *, get_entity: GetEntity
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
    known = built.candidates
    if evidence.all_rejected:
        # Nothing that built-in matching found counts.
        result = _decision(result, _NOTHING.model_copy())
        result._is_rejected = True
        known = None
    hits = _best_hits(evidence.hits)
    if _is_unconfirmed(result):
        evidence = replace(evidence, stored=StoredText())
    decided = (_settle_exact if evidence.exact else _settle_suggestions)(
        result, evidence, hits, get_entity
    )
    if (
        evidence.some_rejected
        and not evidence.unknown
        and decided.status is ResolutionStatus.NO_MATCH
    ):
        decided = _no_match(decided, ReasonCode.CAPABILITY_REJECTED)
    settled = replace(
        built,
        result=decided,
        candidates=_with_evidence(known, hits, decided),
        pack_id=decided.pack_id if decided.is_resolved else built.pack_id,
    )
    settled._set_pack_normalizations(built._pack_normalizations)
    return settled


def list_guesses(settled: PipelineResult, guesses: PipelineResult) -> PipelineResult:
    """List what built-in matching finds for a text that has no match.

    Args:
        settled: The decision, whose candidates are suggestions or come from the
            domains in which the text was not rejected.
        guesses: The built-in result with every domain of the row.
    """
    if guesses.result.status is ResolutionStatus.ERROR:
        return settled
    listed = {c.entity_id for c in guesses.result.candidates}
    own = [c for c in settled.result.candidates if c.entity_id not in listed]
    suggested = [c for c in own if c.match_tier is MatchTier.SUGGESTED]
    near = [c for c in own if c.match_tier is not MatchTier.SUGGESTED]
    kept = [*guesses.result.candidates, *near]
    kept = [*kept[: MAX_RESULT_CANDIDATES - len(suggested)], *suggested]
    known = {c.entity_id for c in settled.candidates or ()}
    found = [c for c in guesses.candidates or () if c.entity_id not in known]
    listing = replace(
        settled,
        result=settled.result.model_copy(update={"candidates": tuple(kept)}),
        candidates=[*(settled.candidates or ()), *found],
    )
    listing._set_pack_normalizations(guesses._pack_normalizations)
    return listing


def is_open(result: ResolutionResult) -> bool:
    """Whether a reranker can change *result*.

    It has candidates, and it is no match for a stored name or code.
    """
    if not result.candidates or result.status is ResolutionStatus.ERROR:
        return False
    return (
        not result.is_resolved
        or result.is_spelling_correction
        or result.match_tier not in EXACT_TIERS
    )


def settle_reranking(details: PipelineResult, reranking: Reranking) -> PipelineResult:
    """Return the decision after the rerankers."""
    if not reranking.changes:
        return details
    result, hits = details.result, []
    if reranking.candidates is not None:
        result = _reordered(result, reranking)
    if reranking.rejected_by is not None:
        result = _no_match(result, ReasonCode.CAPABILITY_REJECTED)
    elif reranking.chosen is not None:
        hits = [_chosen_hit(reranking.chosen, reranking.chosen_by)]
        result = _chosen(result, reranking.chosen, hits[0])
    settled = replace(
        details,
        result=result,
        candidates=_with_evidence(details.candidates, hits, result),
        pack_id=result.pack_id if result.is_resolved else details.pack_id,
    )
    settled._set_pack_normalizations(details._pack_normalizations)
    return settled


def _reordered(result: ResolutionResult, reranking: Reranking) -> ResolutionResult:
    """List the candidates in their new order. The status stays."""
    candidates = reranking.candidates or ()
    if result.is_resolved and reranking.rejected_by is None:
        # The match comes first, whatever its score.
        won = [c for c in result.candidates if c.entity_id == result.entity_id]
        others = [c for c in candidates if c.entity_id != result.entity_id]
        candidates = (*won, *others)[:MAX_RESULT_CANDIDATES]
    # A tie-break needs every exact match that is left.
    gone = {c.entity_id for c in candidates} | reranking.taken_out
    fits = not result.is_ambiguous or (
        all(c.entity_id in gone for c in result.candidates)
        and (
            result.candidates_complete
            or (bool(reranking.taken_out) and not reranking.is_cut)
        )
    )
    reordered = result.model_copy(
        update={"candidates": candidates, "candidates_complete": fits}
    )
    reordered._best_guess = reranking.best_guess
    reordered._corrected_names = tuple(
        c for c in result._corrected_names if c.entity_id not in reranking.taken_out
    )
    reordered._unlisted_exact = tuple(
        c
        for c in (*result.candidates, *result._unlisted_exact)
        if c.entity_id not in gone
        and c.match_tier in EXACT_TIERS
        and not c.is_spelling_correction
    )
    return reordered


def _chosen_hit(chosen: CandidateSummary, reranker: str) -> CapabilityHit:
    # Only a record that has the text as its name can lack a score.
    score = MAX_SUGGESTION_SCORE if chosen.score is None else chosen.score
    return CapabilityHit(
        capability=reranker,
        pack_id=chosen.pack_id or "",
        entity_id=chosen.entity_id,
        field="id",
        value=chosen.entity_id,
        score=score,
    )


def _chosen(
    result: ResolutionResult, chosen: CandidateSummary, hit: CapabilityHit
) -> ResolutionResult:
    """Resolve to the candidate that a reranker chose."""
    evidence = CandidateEvidenceSummary(
        source_name=hit.capability, matched_field=hit.field, matched_value=hit.value
    )
    winner = chosen.model_copy(
        update={
            "score": hit.reported_score,
            "match_tier": hit.tier,
            "is_spelling_correction": False,
            "top_evidence": (evidence, *chosen.top_evidence)[:3],
        }
    )
    others = (c for c in result.candidates if c.entity_id != chosen.entity_id)
    return _decision(
        result,
        ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id=winner.entity_id,
            score=winner.score,
            pack_id=winner.pack_id,
            match_tier=winner.match_tier,
            candidates=(winner, *others)[:MAX_RESULT_CANDIDATES],
            reasons=(ReasonCode.CAPABILITY_SUGGESTION,),
        ),
    )


def _best_hits(hits: Iterable[CapabilityHit]) -> list[CapabilityHit]:
    """Keep the strongest hit of each entity, best first.

    Each capability has its own scale, so an accepted hit comes before a higher score
    that is not.
    """
    ranked = sorted(
        hits,
        key=lambda hit: (
            not hit.accepted,
            -match_strength(hit.tier, corrected=False),
            -(hit.score or 0.0),
            # Equal hits have an order that does not depend on the capabilities'.
            hit.entity_id,
        ),
    )
    best: dict[str, CapabilityHit] = {}
    for hit in ranked:
        best.setdefault(hit.entity_id, hit)
    return list(best.values())


def _is_unconfirmed(result: ResolutionResult) -> bool:
    """Whether the one record with the name is a national body whose country is missing.

    The text may mean the body of another country, so this does not contradict an
    answer.
    """
    return (
        ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY in result.reasons
        and len(result.candidates) == 1
    )


def _settle_exact(
    result: ResolutionResult,
    evidence: CapabilityEvidence,
    hits: list[CapabilityHit],
    get_entity: GetEntity,
) -> ResolutionResult:
    owners = [
        owner
        for owner in evidence.stored.owners
        if owner.pack_id not in evidence.rejected_domains
    ]
    owned = {owner.entity_id for owner in owners}
    named = {hit.entity_id for hit in hits}
    if not named and not evidence.unknown:
        # The row's filters exclude every entity the capabilities named, if any.
        if owners or not evidence.filtered:
            return result
        return _no_match(result, ReasonCode.FILTERED_BY_CONSTRAINT)
    if evidence.unknown and not named and not owners:
        return _no_match(result, ReasonCode.CAPABILITY_UNKNOWN_ENTITY)
    if (
        evidence.unknown
        or len(named) > 1
        or (owners and named.isdisjoint(owned))
        or hits[0].outside
        # One capability names an entity where another says that there is none.
        or any(hit.pack_id in evidence.rejected_domains for hit in hits)
    ):
        listed = {c.entity_id: c for c in result.candidates}
        unnamed = [owner for owner in owners if owner.entity_id not in named]
        rivals = [
            listed.get(owner.entity_id) or owner_summary(owner, get_entity)
            for owner in unnamed[: MAX_RESULT_CANDIDATES + 1]  # one too many shows
        ]
        conflict = _conflict(result, rivals, hits, get_entity)
        answers = defaultdict(set)
        for hit in evidence.hits:
            answers[hit.capability].add(hit.entity_id)
        if (
            len({frozenset(answer) for answer in answers.values()}) > 1
            or (named and evidence.unknown)
            or any(hit.pack_id in evidence.rejected_domains for hit in hits)
        ):
            # The capabilities disagree with each other, so none of them decides.
            conflict._disputed_ids = frozenset(c.entity_id for c in conflict.candidates)
        return conflict
    return _resolved(result, hits[0], ReasonCode.CAPABILITY_MATCH, get_entity)


def _settle_suggestions(
    result: ResolutionResult,
    evidence: CapabilityEvidence,
    hits: list[CapabilityHit],
    get_entity: GetEntity,
) -> ResolutionResult:
    accepted = [hit for hit in hits if hit.accepted]
    if result.is_resolved and result.entity_id is not None:
        rivals = [hit for hit in accepted if hit.entity_id != result.entity_id]
        if rivals or evidence.unknown:
            winner = winning_candidate(result) or CandidateSummary(
                entity_id=result.entity_id,
                score=result.score,
                pack_id=result.pack_id,
                match_tier=result.match_tier,
                is_spelling_correction=result.is_spelling_correction,
            )
            others = [hit for hit in hits if hit.entity_id != result.entity_id]
            return _conflict(result, [winner], others, get_entity)
    elif result.status is ResolutionStatus.NO_MATCH or _is_unconfirmed(result):
        if accepted:
            if evidence.unknown or len(accepted) > 1 or accepted[0].outside:
                conflict = _conflict(result, [], hits, get_entity)
                if len(accepted) > 1 and accepted[0].score == accepted[1].score:
                    conflict._disputed_ids = frozenset(
                        c.entity_id for c in conflict.candidates
                    )
                return conflict
            return _resolved(
                result, accepted[0], ReasonCode.CAPABILITY_SUGGESTION, get_entity
            )
        if evidence.unknown:
            result = _no_match(result, ReasonCode.CAPABILITY_UNKNOWN_ENTITY)
        elif evidence.filtered and result.status is ResolutionStatus.NO_MATCH:
            result = _no_match(result, ReasonCode.FILTERED_BY_CONSTRAINT)
    candidates = _listing(result.candidates, hits, get_entity, most=_MAX_SUGGESTIONS)
    if candidates == result.candidates:
        return result
    listed = {c.entity_id for c in candidates}
    fits = not result.is_ambiguous or (
        result.candidates_complete
        and all(c.entity_id in listed for c in (*result.candidates, *accepted))
    )
    return result.model_copy(
        update={"candidates": candidates, "candidates_complete": fits}
    )


def _resolved(
    result: ResolutionResult,
    hit: CapabilityHit,
    reason: ReasonCode,
    get_entity: GetEntity,
) -> ResolutionResult:
    score = hit.reported_score
    if result.is_resolved and result.entity_id == hit.entity_id:
        # The built-in match agrees, so its evidence can only raise the score.
        score = max(score, result.score or 0.0)
    winner = _summary(hit, get_entity).model_copy(update={"score": score})
    others = tuple(c for c in result.candidates if c.entity_id != hit.entity_id)
    return _decision(
        result,
        ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id=hit.entity_id,
            score=score,
            pack_id=hit.pack_id,
            match_tier=hit.tier,
            candidates=(winner, *others)[:MAX_RESULT_CANDIDATES],
            reasons=(reason,),
        ),
    )


def _conflict(
    result: ResolutionResult,
    rivals: list[CandidateSummary],
    hits: list[CapabilityHit],
    get_entity: GetEntity,
) -> ResolutionResult:
    """Report the built-in rivals and the capabilities' answers as ambiguous."""
    candidates = _listing(
        tuple(rivals), hits, get_entity, most=MAX_RESULT_CANDIDATES - bool(rivals)
    )
    leading = max(
        candidates,
        key=lambda c: match_strength(c.match_tier, corrected=c.is_spelling_correction),
    )
    packs = {c.pack_id for c in candidates}
    described = [_with_parent(c, get_entity) for c in candidates[:LISTED_CANDIDATES]]
    return _decision(
        result,
        ResolutionResult(
            status=ResolutionStatus.AMBIGUOUS,
            pack_id=packs.pop() if len(packs) == 1 else None,
            match_tier=leading.match_tier,
            is_spelling_correction=leading.is_spelling_correction,
            candidates=(*described, *candidates[LISTED_CANDIDATES:]),
            candidates_complete=len(candidates)
            == len({c.entity_id for c in (*rivals, *hits)}),
            reasons=(ReasonCode.CAPABILITY_CONFLICT,),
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
    decided._cause = built._cause
    decided._is_rejected = built._is_rejected
    return decided


def _listing(
    kept: tuple[CandidateSummary, ...],
    hits: list[CapabilityHit],
    get_entity: GetEntity,
    *,
    most: int,
) -> tuple[CandidateSummary, ...]:
    """Add up to *most* hits that *kept* does not list, making room if needed."""
    listed = {c.entity_id for c in kept}
    new = [hit for hit in hits if hit.entity_id not in listed]
    added = [_summary(hit, get_entity) for hit in new[:most]]
    return (*kept[: MAX_RESULT_CANDIDATES - len(added)], *added)


def _summary(hit: CapabilityHit, get_entity: GetEntity) -> CandidateSummary:
    owner = Owner(hit.pack_id, hit.entity_id, hit.tier)
    return owner_summary(owner, get_entity).model_copy(
        update={
            "score": hit.reported_score,
            "top_evidence": (
                CandidateEvidenceSummary(
                    source_name=hit.capability,
                    matched_field=hit.field,
                    matched_value=hit.value,
                ),
            ),
        }
    )


def owner_summary(owner: Owner, get_entity: GetEntity) -> CandidateSummary:
    """Describe a record that has the text as its name or code."""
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
    hits: list[CapabilityHit],
    decided: ResolutionResult,
) -> list[Candidate] | None:
    """Add each hit to the full candidates, where explanations read it."""
    if not hits:
        return candidates
    full = list(candidates or ())
    for hit in hits:
        evidence = CandidateEvidence(
            entity_id=hit.entity_id,
            source_name=hit.capability,
            raw_score=EXACT_ANSWER_SCORE if hit.score is None else hit.score,
            matched_field=hit.field,
            matched_value=hit.value,
            match_tier=hit.tier,
        )
        won = decided.entity_id == hit.entity_id and decided.match_tier is hit.tier
        score = (won and decided.score) or hit.reported_score
        scores = ScoreSummary(raw_score=score, calibrated_score=score)
        known = next((c for c in full if c.entity_id == hit.entity_id), None)
        if known is None:
            found = Candidate(
                entity_id=hit.entity_id,
                sources=[evidence],
                scores=scores,
            )
            found._set_origin_pack_id(hit.pack_id)
            full.append(found)
            continue
        known.sources = [evidence, *known.sources]
        if won:
            known.scores = scores
    return full
