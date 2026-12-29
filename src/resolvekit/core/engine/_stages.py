"""Pipeline stage functions for the resolution process.

Each function in this module corresponds to a logical phase of the resolution
pipeline and receives all its state as arguments, so tests can call it without
a PipelineRunner.
"""

import time
from collections.abc import Callable

from resolvekit.core.engine.interfaces import (
    CandidateSource,
    Constraint,
    FeatureExtractor,
    Scorer,
    SourcePhase,
)
from resolvekit.core.engine.tier_utils import (
    DEFAULT_FALLBACK_SCORE,
    EXACT_TIERS,
    match_tier_rank,
)
from resolvekit.core.explain import TraceSink
from resolvekit.core.explain.events import EventType, TraceEvent
from resolvekit.core.explain.helpers import trace_enabled
from resolvekit.core.model import (
    Candidate,
    CandidateEvidence,
    ConstraintOutcome,
    GenerationContext,
    MatchTier,
    Query,
    ResolutionContext,
    RetrievalSummary,
    ScoreSummary,
)
from resolvekit.core.store import EntityStore

type _EvidenceByEntity = dict[str, list[CandidateEvidence]]


def _truncated_tier(
    source: CandidateSource, evidence_list: list[CandidateEvidence]
) -> MatchTier:
    """Return the strongest tier a truncated source may be hiding.

    A source can emit evidence above its declared tier: geo SymSpell promotes
    close corrections to exact names.
    """
    return max(
        [source.tier, *(ev.match_tier for ev in evidence_list)], key=match_tier_rank
    )


def run_primary_sources(
    query: Query,
    context: ResolutionContext,
    all_evidence: _EvidenceByEntity,
    trace: TraceSink,
    *,
    sources: list[CandidateSource],
    store: EntityStore,
    budget: int,
    deadline: float | None = None,
    eligible_ids: frozenset[str] | None = None,
    retain_eligible: Callable[[list[str]], list[str]] | None = None,
    defer_stops: bool = False,
    after_retirement: Callable[[str, str], list[tuple[str, str]]] | None = None,
) -> tuple[MatchTier | None, bool]:
    """Run the retrieve-phase sources in order.

    Accumulates evidence into ``all_evidence`` (modified in place). Each source
    says when to skip it and when to stop after it. *defer_stops* ignores both.

    Args:
        query: The resolution query.
        context: Resolution context.
        all_evidence: Accumulator for evidence, grouped by entity_id.
        trace: Trace sink for event collection.
        sources: Candidate sources to iterate.
        store: EntityStore to pass to each source.
        budget: Maximum candidates budget passed to GenerationContext.
        deadline: Absolute monotonic deadline; source is skipped if exceeded.
        after_retirement: Finds the replacement of the record that had a code.

    Returns:
        A pair. The first item is the strongest tier at which a source could
        not enumerate all eligible evidence, or None when there is no such
        tier. The second says whether the query is a known code whose owners
        are all out of scope.
    """
    if eligible_ids is not None and not eligible_ids:
        return None, False
    truncated: MatchTier | None = None
    code_out_of_scope = skip_approximate = False
    for source in sources:
        if deadline is not None and time.monotonic() >= deadline:
            break
        if source.phase is not SourcePhase.RETRIEVE:
            continue
        if skip_approximate and source.tier not in EXACT_TIERS:
            continue
        if not defer_stops and source.should_skip(all_evidence):
            continue
        ctx = GenerationContext(
            query=query,
            context=context,
            store=store,
            budget=budget,
            trace=trace,
            deadline=deadline,
            allowed_entity_ids=eligible_ids,
            _retain_eligible=retain_eligible,
            _after_retirement=after_retirement,
        )
        generated = evidence_list = source.generate(ctx)

        code_out_of_scope |= ctx._code_out_of_scope
        skip_approximate |= ctx._skip_approximate
        incomplete = ctx.incomplete
        if eligible_ids is not None:
            evidence_list = [ev for ev in evidence_list if ev.entity_id in eligible_ids]
        # Extension sources may supply evidence without consuming the optional
        # pre-cap callback. Such evidence is still checked before a stop.
        if retain_eligible is not None and evidence_list:
            ids = list(dict.fromkeys(ev.entity_id for ev in evidence_list))
            eligible = set(retain_eligible(ids))
            # A capped source which did not push the scope into its lookup
            # may have eligible owners beyond its visible retrieval window.
            incomplete |= len(ids) >= budget and len(eligible) < len(ids)
            evidence_list = [ev for ev in evidence_list if ev.entity_id in eligible]
        if incomplete:
            truncated = max(
                truncated, _truncated_tier(source, generated), key=match_tier_rank
            )
        accumulate_evidence(evidence_list, all_evidence)

        if (
            not defer_stops
            and truncated is None
            and evidence_list
            and source.should_stop(all_evidence)
        ):
            break
    return truncated, code_out_of_scope


def run_reranker_sources(
    query: Query,
    context: ResolutionContext,
    candidates: list[Candidate],
    trace: TraceSink,
    *,
    sources: list[CandidateSource],
    store: EntityStore,
    budget: int,
    deadline: float | None = None,
) -> None:
    """Run the rerank-phase sources.

    Adds evidence to existing candidates; does NOT re-merge (no new candidates
    are created).

    Args:
        query: The resolution query.
        context: Resolution context.
        candidates: Existing candidates to augment (modified in place).
        trace: Trace sink for event collection.
        sources: Candidate sources to iterate.
        store: EntityStore to pass to each source.
        budget: Maximum candidates budget passed to GenerationContext.
        deadline: Absolute monotonic deadline; source is skipped if exceeded.
    """
    for source in sources:
        if deadline is not None and time.monotonic() >= deadline:
            break
        if source.phase is not SourcePhase.RERANK:
            continue
        ctx = GenerationContext(
            query=query,
            context=context,
            store=store,
            budget=budget,
            trace=trace,
            existing_candidates=candidates,
            deadline=deadline,
        )
        evidence_list = source.generate(ctx)

        add_evidence_to_candidates(evidence_list, candidates)


def _scope_candidate(entity_id: str) -> Candidate:
    # Only constraints that explicitly depend on entity IDs use these placeholders.
    return Candidate.model_construct(
        entity_id=entity_id, sources=[], constraint_outcomes=[]
    )


def retrieval_scope(constraint: Constraint, context: ResolutionContext) -> bool | None:
    scope_check = getattr(constraint, "retrieval_scope", None)
    return scope_check(context) if scope_check is not None else None


def admitted(
    constraint: Constraint,
    context: ResolutionContext,
    entity_ids: set[str],
    store: EntityStore,
) -> set[str] | None:
    """Return what *constraint* admits, or None if only its ``apply`` can tell."""
    filter_ids = getattr(constraint, "_admitted", None)
    return filter_ids(context, entity_ids, store) if filter_ids is not None else None


def named(
    constraint: Constraint,
    query: Query,
    context: ResolutionContext,
    store: EntityStore,
) -> set[str] | None:
    """Return the only entities that the text leaves, or None if it excludes none."""
    names_in_text = getattr(constraint, "_named", None)
    return names_in_text(query, context, store) if names_in_text is not None else None


def accepts_parent(constraint: Constraint, parent_id: str) -> bool:
    """Whether *constraint* may use a parent that no loaded module describes.

    An extension that declares no scope may use any parent.
    """
    context = ResolutionContext(parent_ids=[parent_id])
    if retrieval_scope(constraint, context) is None:
        return True
    check = getattr(constraint, "_accepts_parent", None)
    return check is not None and check(parent_id)


class RetrievalScope:
    """Evaluate built-in hard rules once per queried owner, including recovery."""

    def __init__(
        self,
        query: Query,
        context: ResolutionContext,
        store: EntityStore,
        trace: TraceSink,
        constraints: list[Constraint],
        deadline: float | None = None,
    ) -> None:
        self.query = query
        self.context = context
        self.store = store
        self.trace = trace
        self.deadline = deadline
        self.filters: list[Constraint] = []
        self._checked: dict[int, dict[str, tuple[bool, list[ConstraintOutcome]]]] = {}
        self.has_unchecked = False
        self.filtered = False
        for constraint in constraints:
            scope = retrieval_scope(constraint, context)
            if scope is True:
                self.filters.append(constraint)
                self._checked[id(constraint)] = {}
            elif scope is None:
                self.has_unchecked = True

    def _verdicts(
        self, constraint: Constraint, entity_ids: list[str]
    ) -> dict[str, tuple[bool, list[ConstraintOutcome]]]:
        cached = self._checked[id(constraint)]
        pending = list(dict.fromkeys(eid for eid in entity_ids if eid not in cached))
        if pending:
            scoped = [_scope_candidate(eid) for eid in pending]
            retained = constraint.apply(
                query=self.query,
                context=self.context,
                candidates=scoped,
                store=self.store,
                trace=self.trace,
            )
            allowed = {candidate.entity_id for candidate in retained}
            cached.update(
                (
                    candidate.entity_id,
                    (candidate.entity_id in allowed, candidate.constraint_outcomes),
                )
                for candidate in scoped
            )
            self.filtered |= len(allowed) < len(scoped)
        return cached

    def retain(self, entity_ids: list[str]) -> list[str]:
        """Keep the IDs every hard rule accepts, or none once the deadline passes."""
        for constraint in self.filters:
            if not entity_ids:
                break
            if self.deadline is not None and time.monotonic() >= self.deadline:
                return []
            verdicts = self._verdicts(constraint, entity_ids)
            entity_ids = [eid for eid in entity_ids if verdicts[eid][0]]
        return entity_ids

    def apply(
        self, constraint: Constraint, candidates: list[Candidate]
    ) -> list[Candidate]:
        if id(constraint) not in self._checked:
            return constraint.apply(
                query=self.query,
                context=self.context,
                candidates=candidates,
                store=self.store,
                trace=self.trace,
            )
        verdicts = self._verdicts(
            constraint, [candidate.entity_id for candidate in candidates]
        )
        eligible = []
        for candidate in candidates:
            allowed, outcomes = verdicts[candidate.entity_id]
            candidate.constraint_outcomes.extend(outcomes)
            if allowed:
                eligible.append(candidate)
        return eligible


def apply_constraints(
    query: Query,
    context: ResolutionContext,
    candidates: list[Candidate],
    trace: TraceSink,
    *,
    constraints: list[Constraint],
    store: EntityStore,
    deadline: float | None = None,
    scope: RetrievalScope | None = None,
) -> list[Candidate]:
    """Apply all constraints to filter candidates.

    Args:
        query: The resolution query.
        context: Resolution context.
        candidates: Candidates to filter.
        trace: Trace sink for event collection.
        constraints: Constraint instances to apply in order.
        store: EntityStore to pass to each constraint.
        deadline: Absolute monotonic deadline; constraint is skipped if exceeded.

    Returns:
        Filtered list of candidates.
    """
    for constraint in constraints:
        if deadline is not None and time.monotonic() >= deadline:
            break
        candidates = (
            scope.apply(constraint, candidates)
            if scope is not None
            else constraint.apply(
                query=query,
                context=context,
                candidates=candidates,
                store=store,
                trace=trace,
            )
        )

    return candidates


def score_candidates(
    query: Query,
    context: ResolutionContext,
    candidates: list[Candidate],
    trace: TraceSink,
    *,
    store: EntityStore,
    feature_extractor: FeatureExtractor | None,
    scorer: Scorer | None,
    deadline: float | None = None,
) -> dict[str, float] | None:
    """Score candidates and return probabilities produced by a calibrator.

    Args:
        query: The resolution query.
        context: Resolution context.
        candidates: Candidates to score (modified in place).
        trace: Trace sink for event collection.
        store: EntityStore to pass to the feature extractor.
        feature_extractor: FeatureExtractor instance, or None.
        scorer: Scorer instance, or None.
        deadline: Absolute monotonic deadline; scoring stops if exceeded
            (checked every 8 candidates).
    """
    probabilities: dict[str, float] | None = (
        {} if scorer is not None and scorer._scores_are_probabilities else None
    )
    tracing = trace_enabled(trace)
    if feature_extractor:
        feature_extractor._read_query(query, context, candidates, store)
    for i, candidate in enumerate(candidates):
        if i % 8 == 0 and deadline is not None and time.monotonic() >= deadline:
            break
        if feature_extractor:
            features = feature_extractor.extract(
                query=query,
                context=context,
                candidate=candidate,
                store=store,
                trace=trace,
            )
            candidate.features = features

        if scorer and candidate.features is not None:
            raw_score = scorer.score(candidate.features, candidate.retrieval)
            calibrated = scorer.calibrate(raw_score, query, candidate)
            if probabilities is not None and 0.0 <= calibrated <= 1.0:
                probabilities[candidate.entity_id] = calibrated
            calibrated = min(max(calibrated, 0.0), 1.0)
        else:
            raw_score = (
                candidate.retrieval.best_raw_score
                if candidate.retrieval.best_raw_score is not None
                else DEFAULT_FALLBACK_SCORE
            )
            calibrated = min(max(raw_score, 0.0), 1.0)

        candidate.scores = ScoreSummary(
            raw_score=raw_score,
            calibrated_score=calibrated,
        )
        if tracing:
            trace.emit(
                TraceEvent(
                    event_type=EventType.SCORED,
                    data={"entity_id": candidate.entity_id, "score": calibrated},
                )
            )
    return probabilities


def accumulate_evidence(
    evidence_list: list[CandidateEvidence],
    all_evidence: _EvidenceByEntity,
) -> None:
    """Add evidence entries to the accumulator dict, grouped by entity_id.

    Args:
        evidence_list: New evidence to add.
        all_evidence: Accumulator dict (modified in place).
    """
    for ev in evidence_list:
        all_evidence[ev.entity_id].append(ev)


def add_evidence_to_candidates(
    evidence_list: list[CandidateEvidence],
    candidates: list[Candidate],
) -> None:
    """Add new evidence to existing candidates without re-merging.

    Preserves constraint outcomes and features already computed.  Evidence for
    unknown entity IDs (not in ``candidates``) is silently dropped.

    Args:
        evidence_list: New evidence from reranker sources.
        candidates: Existing candidates to update.
    """
    candidate_map = {c.entity_id: c for c in candidates}

    for ev in evidence_list:
        candidate = candidate_map.get(ev.entity_id)
        if candidate is None:
            continue

        candidate.sources.append(ev)
        merged_signals = {**candidate.retrieval.signals, **ev.signals}

        current_best = candidate.retrieval.best_raw_score or 0
        is_better = ev.raw_score is not None and ev.raw_score > current_best

        candidate.retrieval = RetrievalSummary(
            best_source=ev.source_name
            if is_better
            else candidate.retrieval.best_source,
            best_rank=ev.rank if is_better else candidate.retrieval.best_rank,
            best_raw_score=ev.raw_score
            if is_better
            else candidate.retrieval.best_raw_score,
            signals=merged_signals,
        )


def merge_candidates(
    evidence_by_entity: _EvidenceByEntity,
) -> list[Candidate]:
    """Merge evidence into Candidate objects.

    The candidates get placeholder scores. The pipeline scores them after
    feature extraction.

    Args:
        evidence_by_entity: Evidence grouped by entity_id.

    Returns:
        List of Candidate objects.
    """
    candidates = []

    for entity_id, evidence_list in evidence_by_entity.items():
        best = max(evidence_list, key=lambda e: e.raw_score or 0)

        aggregated_signals: dict[str, float] = {}
        for ev in evidence_list:
            aggregated_signals.update(ev.signals)

        retrieval = RetrievalSummary(
            best_source=best.source_name,
            best_rank=best.rank,
            best_raw_score=best.raw_score,
            signals=aggregated_signals,
        )

        placeholder_score = best.raw_score or DEFAULT_FALLBACK_SCORE

        candidates.append(
            Candidate(
                entity_id=entity_id,
                sources=evidence_list,
                retrieval=retrieval,
                scores=ScoreSummary(
                    raw_score=placeholder_score,
                    calibrated_score=min(placeholder_score, 1.0),
                ),
            )
        )

    return candidates
