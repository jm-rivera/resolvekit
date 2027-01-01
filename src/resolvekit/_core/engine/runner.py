"""Pipeline runner - the core resolution engine."""

from __future__ import annotations

import logging
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Hashable, Sequence
from datetime import date
from functools import cached_property, lru_cache
from typing import TYPE_CHECKING, Any, Final, Literal

if TYPE_CHECKING:
    from resolvekit._core.engine.suggest_rank import NameRow, SuggestCandidate
    from resolvekit._core.store.interface import SuggestEntity

from resolvekit._core._retrieval_health import (
    NO_FAILURES,
    RetrievalFailures,
    record_retrieval_failure,
    retrieval_failures,
)
from resolvekit._core.engine import _stages
from resolvekit._core.engine.interfaces import (
    _TIMEOUT_RESULT,
    CandidateSource,
    Constraint,
    DecisionPolicy,
    FeatureExtractor,
    GroupConstraint,
    PipelineResult,
    Scorer,
    SourcePhase,
)
from resolvekit._core.engine.loaded_groups import LoadedGroups
from resolvekit._core.engine.name_lookup import name_keys
from resolvekit._core.engine.settle import Owner, StoredText
from resolvekit._core.engine.tier_utils import (
    DEFAULT_BUDGET,
    DEFAULT_TOP_K_RESULTS,
    EXACT_TIERS,
    LITERAL_TIERS,
    adds_word,
    build_candidate_summary,
    candidate_reported_tier,
    derive_candidate_match_tier,
    is_literal_exact,
    is_spelling_correction,
    is_weak_correction,
    spelling_correction,
    truncation_blocks_decision,
)
from resolvekit._core.entity_types import has_type
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.explain import NullTraceSink, TraceSink
from resolvekit._core.explain.events import EventType, TraceEvent
from resolvekit._core.explain.helpers import (
    emit_decision,
    emit_pipeline_error,
    trace_enabled,
)
from resolvekit._core.linking import BaseNormalizer, Normalizer
from resolvekit._core.linking.exact_code import check_deadline, lookup_exact_code
from resolvekit._core.linking.record_links import follow_successors
from resolvekit._core.linking.retired import RetiredRecords
from resolvekit._core.model import (
    Candidate,
    CandidateEvidence,
    EntityRecord,
    MatchClass,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.query import NormalizedText, _SpanContext
from resolvekit._core.model.result import Cause
from resolvekit._core.registry import SuggestRules
from resolvekit._core.store import EntityStore
from resolvekit._core.store.interface import SuggestEntity
from resolvekit._core.store.store_view import StoreView
from resolvekit._core.util.name_words import (
    has_number_or_direction,
    other_word,
    replaced_part,
    with_capital_letters,
)
from resolvekit._core.util.normalization import fold_for_match, match_text

logger = logging.getLogger(__name__)

# Each entry can hold every ID of the pack.
_ADMITTED_CACHE_MAX = 8

# Tiers of the matches that need enough of a stored name.
_INEXACT_TIERS = frozenset({MatchTier.FTS, MatchTier.FUZZY})

# Bound the number of per-runner fuzzy pools retained across filters and modes.
_SUGGEST_NAMES_CACHE_MAX = 8

# Fuzzy suggestions that score every name before one of them builds an index.
# The index takes about as long to build as these scans.
_SUGGEST_SCANS_MAX = 8


_INCOMPLETE_EVIDENCE_RESULT = ResolutionResult(
    status=ResolutionStatus.AMBIGUOUS,
    reasons=(ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,),
)

# The reason for each result of replaced_part().
_REPLACED: Final[dict[str, ReasonCode]] = {
    "number": ReasonCode.OTHER_NUMBER,
    "direction": ReasonCode.OTHER_DIRECTION,
}

_NO_CANDIDATES_RESULT = ResolutionResult(
    status=ResolutionStatus.NO_MATCH,
    reasons=(ReasonCode.NO_CANDIDATES,),
)

_FILTERED_RESULT = ResolutionResult(
    status=ResolutionStatus.NO_MATCH,
    reasons=(ReasonCode.FILTERED_BY_CONSTRAINT,),
)


class PipelineRunner:
    """The resolution pipeline of one pack.

    ``MultiPackRunner`` holds one for each pack and is the backend of a resolver.
    The pipeline has these steps:
    1. Generate candidates from ALL sources (including rerankers)
    2. Merge candidates (dedup by entity_id)
    3. Apply constraints
    4. Extract features
    5. Score and calibrate
    6. Decide final result
    """

    def __init__(
        self,
        trace_sink: TraceSink | None = None,
        store: EntityStore | None = None,
        sources: list[CandidateSource] | None = None,
        constraints: list[Constraint] | None = None,
        feature_extractor: FeatureExtractor | None = None,
        scorer: Scorer | None = None,
        budget: int = DEFAULT_BUDGET,
        pack_id: str | None = None,
        candidate_ordering_key: Callable[[str], int | None] | None = None,
        code_normalizer: Normalizer | None = None,
        *,
        decision_policy: DecisionPolicy,
        groups: LoadedGroups | None = None,
        retired: RetiredRecords | None = None,
        find_parent: Callable[[str], EntityRecord | None] | None = None,
        suggest_rules: SuggestRules | None = None,
    ) -> None:
        self._trace = trace_sink if trace_sink is not None else NullTraceSink()
        self._store = store
        self._sources = sources or []
        groups = groups or LoadedGroups(
            {pack_id or "": store} if store is not None else {}
        )
        self._constraints = [
            constraint.with_groups(groups)
            if isinstance(constraint, GroupConstraint)
            else constraint
            for constraint in constraints or ()
            if store is None or constraint._applies_to(store)
        ]
        empty_context = ResolutionContext()
        self._has_unchecked_scope = any(
            constraint.retrieval_scope(empty_context) is None
            for constraint in self._constraints
        )
        # The IDs that the filters of a context admit, with the filters still to apply.
        self._admitted_ids: dict[Hashable, tuple[frozenset[str], list[Constraint]]] = {}
        self._feature_extractor = feature_extractor
        self._scorer = scorer
        self._decision_policy = decision_policy
        self._budget = budget
        self._pack_id = pack_id
        self._suggest_rules = suggest_rules or SuggestRules()
        self._code_normalizer: Normalizer = (
            code_normalizer if code_normalizer is not None else BaseNormalizer()
        )
        from resolvekit._core.engine.enrichment import (
            ResultEnricher,
        )  # local to avoid circular

        self._enricher = ResultEnricher(
            store=store,
            sources=self._sources,
            pack_id=pack_id,
            candidate_ordering_key=candidate_ordering_key,
            find_parent=find_parent,
        )
        self._view = StoreView(
            [(pack_id or "", store)] if store is not None else [], retired=retired
        )

    def warm(self) -> None:
        """Eagerly build all lazily-constructed source indexes.

        Calls ``_warm_from()`` on every candidate source. A source that raises during
        warm-up is silently skipped (debug-logged); it degrades to its normal
        lazy-build path. Safe to call concurrently. Per-source build locks
        make the operation idempotent.
        """
        for source in self._sources:
            try:
                if self._store is None:
                    source.warm()
                else:
                    source._warm_from(self._store)
            except Exception:
                logger.debug(
                    "warm() failed for source %r; source will build lazily",
                    source.name,
                    exc_info=True,
                )

    def _exact_code_matches(
        self,
        system: str,
        value: str,
        context: ResolutionContext,
        *,
        shown: frozenset[str] | None = None,
        pack_filter: frozenset[str] | None,
        deadline: float | None,
        pad: bool,
        trace: TraceSink | None = None,
    ) -> tuple[list[tuple[str | None, str]], bool]:
        store = self._require_store()
        normalized, ids = lookup_exact_code(
            system,
            value,
            normalize=self._code_normalizer.normalize_code,
            lookup=self._view.lookup_code,
            deadline=deadline,
            pad=pad,
        )
        if shown is not None:
            ids = [entity_id for entity_id in ids if entity_id in shown]
        if not ids or not self._constraints:
            return [(self._pack_id, entity_id) for entity_id in ids], False
        ids = follow_successors(ids, store=store, as_of=context.as_of)

        query = Query(
            raw_text=value,
            normalized=NormalizedText(original=value, normalized=normalized),
            domains=pack_filter,
        )
        candidates = _stages.merge_candidates(
            {
                entity_id: [
                    CandidateEvidence(
                        entity_id=entity_id,
                        source_name="explicit_code",
                        matched_field=f"code.{system}",
                        matched_value=value,
                        match_tier=MatchTier.EXACT_CODE,
                    )
                ]
                for entity_id in ids
            }
        )
        candidates = _stages.apply_constraints(
            query,
            context,
            candidates,
            trace if trace is not None else self._trace,
            constraints=self._constraints,
            store=store,
            deadline=deadline,
        )
        check_deadline(deadline)
        return [
            (self._pack_id, candidate.entity_id) for candidate in candidates
        ], not candidates

    # Lookups for custom capabilities

    def _exact_sources(self) -> list[CandidateSource]:
        """The selected sources that look a text up as a stored code or name.

        A source of unaccented names is left out, since its matches are corrections.
        """
        return [
            source
            for source in self._sources
            if source.phase is SourcePhase.RETRIEVE
            and source.tier in EXACT_TIERS
            and not source._links_detected_names
        ]

    @cached_property
    def _finds_names(self) -> bool:
        return any(s.tier is MatchTier.EXACT_NAME for s in self._exact_sources())

    def _hard_filters(self, context: ResolutionContext) -> list[Constraint]:
        """The constraints that can exclude an entity on its own in *context*."""
        return [
            constraint
            for constraint in self._constraints
            if constraint.retrieval_scope(context) is not False
        ]

    def _stored_text(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        shown: frozenset[str] | None,
        deadline: float | None,
    ) -> StoredText:
        """Look *query* up with the selected exact sources, within *context*.

        *shown* are the only entities that exist for the call, or None for all.

        The number of owners is not limited, so a missing one is no owner.
        """
        store = self._require_store()
        trace = NullTraceSink()
        filters = self._hard_filters(context)
        scope = _stages.RetrievalScope(query, context, store, trace, filters, deadline)
        offered = False

        def retain(entity_ids: list[str]) -> list[str]:
            nonlocal offered
            if shown is not None:
                entity_ids = [eid for eid in entity_ids if eid in shown]
            offered |= bool(entity_ids)
            return scope.retain(entity_ids)

        hidden_code = False
        found: dict[str, list[CandidateEvidence]] = defaultdict(list)
        in_use = self._sources_for(context)
        for source in [s for s in self._exact_sources() if s in in_use]:
            offered, before = False, len(found)
            _stages.run_primary_sources(
                query,
                context,
                found,
                trace,
                sources=[source],
                store=store,
                budget=sys.maxsize,
                deadline=deadline,
                retain_eligible=retain,
                after_retirement=self._view.owners_after_retirement,
            )
            if len(found) > before:
                if source.should_stop(found):
                    break
            elif source.tier is MatchTier.EXACT_CODE:
                hidden_code |= offered
        kept = _stages.apply_constraints(
            query,
            context,
            _stages.merge_candidates(found),
            trace,
            constraints=filters,
            store=store,
            scope=scope,
        )
        pack_id = self._pack_id or ""
        return StoredText(
            tuple(
                Owner(pack_id, c.entity_id, derive_candidate_match_tier(c))
                for c in kept
            ),
            hidden_code,
        )

    def _retain(
        self,
        query: Query,
        context: ResolutionContext,
        entity_ids: list[str],
        *,
        deadline: float | None,
        trace: TraceSink | None = None,
    ) -> list[str]:
        """Keep the IDs that every hard filter accepts for the row's text.

        Raises:
            TimeoutError: If *deadline* passes before every filter has run.
        """
        filters = self._hard_filters(context)
        if not entity_ids or not filters:
            return entity_ids
        evidence = {
            entity_id: [
                CandidateEvidence(
                    entity_id=entity_id,
                    source_name="capability",
                    match_tier=MatchTier.EXACT_CODE,
                )
            ]
            for entity_id in entity_ids
        }
        kept = _stages.apply_constraints(
            query,
            context,
            _stages.merge_candidates(evidence),
            trace if trace is not None else NullTraceSink(),
            constraints=filters,
            store=self._require_store(),
            deadline=deadline,
        )
        # A filter that the deadline skipped would let excluded entities through.
        check_deadline(deadline)
        return [candidate.entity_id for candidate in kept]

    def _admits_all(self, context: ResolutionContext) -> bool:
        """Whether no filter can exclude an entity in *context*."""
        return not self._hard_filters(context)

    def _admitted(self, query: Query, context: ResolutionContext) -> frozenset[str]:
        """Return every stored ID that ``_retain`` keeps."""
        store = self._require_store()
        filters = self._hard_filters(context)
        # Without a date, the members of a group are those of today.
        key = (
            context.model_copy(update={"hints": {}})._cache_key(),
            date.today() if context.parent_ids else None,
        )
        found = self._admitted_ids.get(key)
        if found is None:
            entity_ids, slow = store.all_entity_ids(), []
            for constraint in filters:
                kept = constraint._admitted(context, entity_ids, store)
                if kept is None:
                    slow.append(constraint)
                else:
                    entity_ids = kept
            found = (frozenset(entity_ids), slow)
            self._admitted_ids[key] = found
            # Another thread may drop the same entries.
            for oldest in list(self._admitted_ids)[:-_ADMITTED_CACHE_MAX]:
                self._admitted_ids.pop(oldest, None)
        entity_ids, slow = found
        for constraint in filters:
            named = constraint._named(query, context, store)
            if named is not None:
                entity_ids &= named
        if slow:
            kept = self._retain(query, context, list(entity_ids), deadline=None)
            return frozenset(kept)
        return entity_ids

    def _require_store(self) -> EntityStore:
        """Return the configured store or raise if missing."""
        if self._store is None:
            raise ValueError("Pipeline requires a store to be configured")
        return self._store

    # What the pack holds and applies

    @cached_property
    def available_code_systems(self) -> frozenset[str]:
        """Return all code systems available in this pack's store."""
        return self._view.available_code_systems()

    def context_keys(self) -> frozenset[str]:
        """Return the fields of a context that this pack applies."""
        return frozenset().union(
            *(constraint.context_keys for constraint in self._constraints)
        )

    @cached_property
    def available_attributes(self) -> frozenset[str]:
        """Return the names of all entity attributes in this pack's store."""
        return self._view.available_attributes()

    @cached_property
    def name_languages(self) -> frozenset[str] | None:
        """Return the languages of the names in this pack, or None if unknown."""
        return self._view.name_languages()

    # Suggestions, which bypass the resolution pipeline

    @cached_property
    def _whole_names(self) -> dict[str, list[NameRow]]:
        """The names that match only as a whole, by their folded text."""
        names: dict[str, list[NameRow]] = {}
        for row in self._require_store()._iter_whole_names():
            names.setdefault(match_text(row[0]), []).append(row)
        return names

    @cached_property
    def _suggest_names_cache(self):
        """Keep capped automatic pools separate from explicitly unbounded ones."""
        from resolvekit._core.engine.suggest_rank import (
            FUZZY_AUTO_MAX_NAMES,
            FuzzyNameIndex,
            collect_fuzzy_names,
        )

        store = self._require_store()
        skipped = self._suggest_rules.skip_fuzzy_types

        def load(prefixes: frozenset[str] | None, auto: bool) -> list[NameRow] | None:
            if auto and prefixes is not None:
                # Without a type to look for, the store would read every name.
                prefixes = frozenset(p for p in prefixes if not has_type(p, skipped))
                if not prefixes:
                    return []
            try:
                return collect_fuzzy_names(
                    store.iter_suggest_names(
                        entity_type_prefixes=prefixes,
                        entity_type_exclude_prefixes=skipped if auto else None,
                    ),
                    FUZZY_AUTO_MAX_NAMES if auto else None,
                )
            except NotImplementedError:
                return []

        @lru_cache(maxsize=_SUGGEST_NAMES_CACHE_MAX)
        def pool(prefixes: frozenset[str] | None, auto: bool):
            # An empty list means no retrieval is possible (empty or over cap).
            # None means we haven't checked, so skipping the work is a timeout.
            names: list[NameRow] | None = None
            choices: list[str] = []
            index: FuzzyNameIndex | None = None
            reads = 0

            def get(
                deadline: float | None,
            ) -> tuple[list[NameRow], list[str], FuzzyNameIndex | None]:
                nonlocal names, choices, index, reads
                if deadline is not None and time.monotonic() >= deadline:
                    if names is None or names:
                        record_retrieval_failure(ReasonCode.TIMEOUT)
                    return [], [], None
                if names is None:
                    loaded = load(prefixes, auto) or []
                    choices = [row[0] for row in loaded]
                    names = loaded
                reads += 1
                # The index is still partly built while queries use it, and a scan is
                # the safer way to meet a deadline.
                if deadline is not None:
                    return names, choices, None
                # A larger pool takes seconds to index, which one query would wait for.
                if (
                    index is None
                    and reads > _SUGGEST_SCANS_MAX
                    and 0 < len(names) <= FUZZY_AUTO_MAX_NAMES
                ):
                    index = FuzzyNameIndex(choices)
                return names, choices, index

            return get

        return pool

    def _suggest_literals(
        self,
        *,
        query_norm: str,
        top_k: int,
        entity_type_prefixes: frozenset[str] | None,
        deadline: float | None,
    ) -> dict[str, SuggestCandidate]:
        """Return this pack's literal candidates by entity ID, unsorted.

        ``top_k`` sizes the retrieval pool. The result can hold more entries.
        """
        from resolvekit._core.engine import suggest_rank

        store = self._store
        if (
            not fold_for_match(query_norm)
            or store is None
            or entity_type_prefixes == frozenset()
        ):
            return {}

        try:
            entities = self._read_literals(
                store,
                query_norm,
                entity_type_prefixes,
                pool=min(max(top_k * 5, 50), 500),
                deadline=deadline,
            )
        except TimeoutError:
            record_retrieval_failure(ReasonCode.TIMEOUT)
            return {}

        # The search does not find a name that matches only as a whole.
        query_text = match_text(query_norm)
        for entity_id in {row[1] for row in self._whole_names.get(query_text, ())}:
            if (record := store.get_entity(entity_id)) is not None:
                entities[entity_id] = SuggestEntity.from_record(record, with_names=True)

        typed = suggest_rank.typed_text(query_norm)
        candidates: dict[str, SuggestCandidate] = {}
        for entity_id, entity in entities.items():
            if not has_type(entity.entity_type, entity_type_prefixes):
                continue
            item = suggest_rank.lexical_candidate(
                entity_id,
                entity,
                query_text,
                typed=typed,
                ranked=has_type(entity.entity_type, self._suggest_rules.ranked_types),
                pack_id=self._pack_id,
                store=store,
            )
            if item is not None:
                candidates[entity_id] = item
        return candidates

    def _suggested_code(self, owner: Owner, code: str) -> SuggestCandidate | None:
        """Return the owner of *code* as a suggestion that the whole text matches."""
        from resolvekit._core.engine import suggest_rank

        store = self._require_store()
        record = store.get_entity(owner.entity_id)
        if record is None:
            return None
        entity = SuggestEntity.from_record(record, with_names=False)
        return suggest_rank.SuggestCandidate(
            entity_id=owner.entity_id,
            match_class=MatchClass.EXACT_PREFIX,
            exact_match=True,
            typo_count=0,
            prominence=entity.prominence,
            name_kind_rank=suggest_rank.name_kind_rank("abbr"),
            matched_value_norm=code.casefold(),
            match_score=None,
            pack_id=self._pack_id,
            entity_type=entity.entity_type,
            canonical_name=entity.canonical_name,
            matched_value=code,
            ranked=has_type(entity.entity_type, self._suggest_rules.ranked_types),
            ended=suggest_rank.has_ended(entity),
            is_code=True,
            _store=store,
        )

    @staticmethod
    def _read_literals(
        store: EntityStore,
        query_norm: str,
        entity_type_prefixes: frozenset[str] | None,
        *,
        pool: int,
        deadline: float | None,
    ) -> dict[str, SuggestEntity]:
        """Return the entities with a name that may hold the query, and those names.

        Raises:
            TimeoutError: If *deadline* passes before the names are read.
        """
        covers_infix = store._suggest_prefix_covers_infix
        if covers_infix:
            entities = store._suggest_matches(
                query_norm, entity_type_prefixes, pool, deadline=deadline
            )
            if entities is not None:
                return entities
        check_deadline(deadline)
        hits = store._search_suggest_prefix(
            query_norm, entity_type_prefixes, pool, deadline=deadline
        )
        if not covers_infix:
            if deadline is not None and time.monotonic() >= deadline:
                record_retrieval_failure(ReasonCode.TIMEOUT)
            else:
                hits = [
                    *hits,
                    *store.search_token_infix(
                        query_norm,
                        entity_type_prefixes=entity_type_prefixes,
                        limit=pool,
                    ),
                ]
        return store._suggest_entities(
            list(dict.fromkeys(hit[0] for hit in hits)), query_norm, deadline=deadline
        )

    def _suggest_fuzzy(
        self,
        literals: dict[str, SuggestCandidate],
        *,
        query_norm: str,
        top_k: int,
        entity_type_prefixes: frozenset[str] | None,
        fuzzy: Literal["auto", "always", "never"],
        deadline: float | None,
    ) -> list[SuggestCandidate]:
        """Add fuzzy candidates to *literals* when they can reach the top ``top_k``.

        Every literal match ranks ahead of every fuzzy one, so ``top_k`` literal
        entities leave nothing for fuzzy matching to add, even for ``"always"``.

        Returns:
            Every candidate, sorted.
        """
        from resolvekit._core.engine import suggest_rank

        candidates = dict(literals)
        store = self._store
        if (
            store is not None
            and fold_for_match(query_norm)
            and entity_type_prefixes != frozenset()
            and len(literals) < top_k
            and fuzzy != "never"
        ):
            names, choices, index = self._suggest_names_cache(
                entity_type_prefixes, fuzzy == "auto"
            )(deadline)
            if names and deadline is not None and time.monotonic() >= deadline:
                record_retrieval_failure(ReasonCode.TIMEOUT)
                names = []
            query_text = match_text(query_norm)
            best: dict[str, suggest_rank.FuzzyMatch] = {}
            matches = suggest_rank.fuzzy_matches(
                query_norm,
                names,
                limit=suggest_rank.SUGGEST_FUZZY_POOL_SIZE,
                choices=choices,
                index=index,
            )
            close = [
                match
                for match in matches
                if suggest_rank.is_misspelt_name(query_text, match.row[0])
            ]
            if names:
                close += suggest_rank.misspelt_whole_names(
                    query_text, self._whole_names
                )
            for match in close:
                entity_id = match.row[1]
                # A literal match always outranks a fuzzy one for the same entity.
                if entity_id in literals:
                    continue
                current = best.get(entity_id)
                if current is None or match.rank() < current.rank():
                    best[entity_id] = match
            # Typos rank ahead of prominence, so read entities in typo order and
            # stop once the ones read fill the free places.
            ranked = sorted(best.values(), key=lambda match: match.typo_count)
            start = 0
            while start < len(ranked) and len(candidates) < top_k:
                end = min(start + top_k - len(candidates), len(ranked))
                last_typo_count = ranked[end - 1].typo_count
                while end < len(ranked) and ranked[end].typo_count == last_typo_count:
                    end += 1
                batch = sorted(match.row[1] for match in ranked[start:end])
                for entity_id, entity in store._suggest_entities(batch).items():
                    if has_type(entity.entity_type, entity_type_prefixes):
                        candidates[entity_id] = best[entity_id].candidate(
                            prominence=entity.prominence,
                            pack_id=self._pack_id,
                            entity_type=entity.entity_type,
                            canonical_name=entity.canonical_name,
                            ranked=has_type(
                                entity.entity_type, self._suggest_rules.ranked_types
                            ),
                            ended=suggest_rank.has_ended(entity),
                            store=store,
                        )
                start = end

        return sorted(candidates.values(), key=suggest_rank.sort_key)

    def resolve_detailed(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
        _ranked: bool = False,
        _allowed: frozenset[str] | None = None,
        _names_only: bool = False,
        _budget: int = 0,
    ) -> PipelineResult:
        """Run the resolution pipeline and return full pipeline data including candidates."""
        details = self._run(
            query,
            context,
            trace_sink=trace_sink,
            deadline=deadline,
            _ranked=_ranked,
            _allowed=_allowed,
            _names_only=_names_only,
            _budget=_budget,
        )
        if self._pack_id is not None and details.candidates:
            for candidate in details.candidates:
                candidate._set_origin_pack_id(self._pack_id)
        return details

    def _run(  # noqa: PLR0911 (resolution dispatch naturally has many early returns)
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
        _ranked: bool = False,
        _allowed: frozenset[str] | None = None,
        _names_only: bool = False,
        _budget: int = 0,
    ) -> PipelineResult:
        """Run the resolution pipeline, returning a PipelineResult with candidates.

        Deadline checks are cooperative: a single blocking C-level call (e.g. a
        SymSpell lookup) cannot be preempted mid-call; checks occur between
        pipeline phases, not within them.

        Args:
            query: The resolution query
            context: Resolution context
            trace_sink: Optional per-call trace sink (falls back to self._trace)
            deadline: Absolute monotonic time by which the call must return.
                When exceeded, returns ERROR/TIMEOUT immediately.
            _budget: Most candidates to take from each source, if that is more
                than the budget of the runner. It can change the decision.

        Returns:
            PipelineResult with result and full candidate list.
        """
        store = self._require_store()

        trace = trace_sink if trace_sink is not None else self._trace

        probabilities: dict[str, float] | None = None
        truncated: MatchTier | None = None
        code_out_of_scope = False
        scope = None
        if self._constraints and (
            self._has_unchecked_scope
            or context.entity_types
            or context.as_of
            or context.parent_ids
            or context.country
            or context.attributes
        ):
            scope = _stages.RetrievalScope(
                query, context, store, trace, self._constraints, deadline
            )
        retain_eligible = scope.retain if scope is not None and scope.filters else None

        def suggested(entity_ids: list[str]) -> list[str]:
            if _allowed is not None:
                entity_ids = [eid for eid in entity_ids if eid in _allowed]
            return retain_eligible(entity_ids) if retain_eligible else entity_ids

        def _make_result(
            result: ResolutionResult, final_candidates: list[Candidate] | None = None
        ) -> PipelineResult:
            # A failure while the result is described cannot have hidden a match.
            failures = retrieval_failures.get()
            if _ranked:
                return PipelineResult(
                    result=self._with_failures(result, failures),
                    candidates=final_candidates,
                )
            enriched_result = self._enricher.finalize_result(
                result=result,
                final_candidates=final_candidates,
                context=context,
                # A search for a stored name has no use for similar names.
                query=None if _names_only else query,
                retain_eligible=suggested,
            )
            enriched_result._code_out_of_scope = code_out_of_scope
            enriched_result._place_in_capitals = any(
                candidate._place_in_capitals for candidate in final_candidates or ()
            )
            if ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in enriched_result.reasons:
                enriched_result._incomplete_tier = truncated
            if (
                enriched_result.is_ambiguous
                and final_candidates is not None
                and ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE
                not in enriched_result.reasons
            ):
                enriched_result._candidate_preview_complete = len(
                    enriched_result.candidates
                ) == len(final_candidates)
            if enriched_result.is_ambiguous and final_candidates is not None:
                listed = {item.entity_id for item in enriched_result.candidates}
                enriched_result._unlisted_exact = tuple(
                    build_candidate_summary(candidate).model_copy(
                        update={"pack_id": self._pack_id}
                    )
                    for candidate in final_candidates
                    if candidate.entity_id not in listed and is_literal_exact(candidate)
                )
            if (
                probabilities
                and enriched_result.candidates
                and self._pack_id is not None
            ):
                enriched_result._calibrated_scores = tuple(
                    (self._pack_id, item.entity_id, probabilities[item.entity_id])
                    for item in enriched_result.candidates
                    if item.entity_id in probabilities
                    and probabilities[item.entity_id] == item.score
                )
            return PipelineResult(
                result=self._with_failures(enriched_result, failures),
                candidates=final_candidates,
            )

        sources = (
            [s for s in self._exact_sources() if s.tier is MatchTier.EXACT_NAME]
            if _names_only
            else self._sources_for(context)
        )
        budget = max(self._budget, _budget)
        constraints = self._constraints
        feature_extractor = self._feature_extractor
        scorer = self._scorer

        token = retrieval_failures.set(NO_FAILURES)
        try:
            all_evidence: dict[str, list[CandidateEvidence]] = defaultdict(list)
            truncated, code_out_of_scope = _stages.run_primary_sources(
                query,
                context,
                all_evidence,
                trace,
                sources=sources,
                store=store,
                budget=budget,
                deadline=deadline,
                retain_eligible=retain_eligible,
                defer_stops=scope is not None and scope.has_unchecked,
                eligible_ids=_allowed,
                after_retirement=self._view.owners_after_retirement,
            )

            if deadline is not None and time.monotonic() >= deadline:
                return _make_result(_TIMEOUT_RESULT)

            candidates = _stages.merge_candidates(all_evidence)
            if trace_enabled(trace):
                trace.emit(
                    TraceEvent(
                        event_type=EventType.CANDIDATES_MERGED,
                        data={"count": len(candidates)},
                    )
                )

            if not candidates:
                return _make_result(
                    _INCOMPLETE_EVIDENCE_RESULT
                    if truncated is not None
                    else _FILTERED_RESULT
                    if scope is not None and scope.filtered
                    else _NO_CANDIDATES_RESULT
                )

            # Sort by initial retrieval score so rerankers process strongest first
            candidates.sort(
                key=lambda c: c.retrieval.best_raw_score or 0.0, reverse=True
            )

            _stages.run_reranker_sources(
                query,
                context,
                candidates,
                trace,
                sources=sources,
                store=store,
                budget=budget,
                deadline=deadline,
            )

            if deadline is not None and time.monotonic() >= deadline:
                return _make_result(_TIMEOUT_RESULT)

            candidates = _stages.apply_constraints(
                query,
                context,
                candidates,
                trace,
                constraints=constraints,
                store=store,
                deadline=deadline,
                scope=scope,
            )
            if not candidates:
                return _make_result(
                    _INCOMPLETE_EVIDENCE_RESULT
                    if truncated is not None
                    else _FILTERED_RESULT
                )

            if deadline is not None and time.monotonic() >= deadline:
                return _make_result(_TIMEOUT_RESULT)

            probabilities = _stages.score_candidates(
                query,
                context,
                candidates,
                trace,
                store=store,
                feature_extractor=feature_extractor,
                scorer=scorer,
                deadline=deadline,
            )

            if deadline is not None and time.monotonic() >= deadline:
                return _make_result(_TIMEOUT_RESULT)

            candidates.sort(key=lambda c: c.scores.calibrated_score, reverse=True)

            if _ranked:
                result = (
                    _INCOMPLETE_EVIDENCE_RESULT
                    if truncated is not None
                    else ResolutionResult(
                        status=ResolutionStatus.NO_MATCH,
                    )
                )
                return _make_result(result, candidates)

            result = self._decide(
                query, context, candidates, trace, truncated=truncated
            )
            if self._lacks_country(query, context, result, candidates):
                emit_decision(
                    trace,
                    ResolutionStatus.AMBIGUOUS,
                    reason=ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY,
                )
                rejected = result._rejected_ids
                result = result.model_copy(
                    update={
                        "status": ResolutionStatus.AMBIGUOUS,
                        "entity_id": None,
                        "score": None,
                        "reasons": (ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY,),
                    }
                )
                result._rejected_ids = rejected
                if context.country or context.parent_ids:
                    result._disputed_ids = frozenset(
                        c.entity_id for c in result.candidates
                    )
            return _make_result(result, candidates)

        except ResolverClosedError:
            raise
        except Exception as e:
            emit_pipeline_error(trace, e)
            return _make_result(ResolutionResult._from_error(e))
        finally:
            retrieval_failures.reset(token)

    def _with_failures(
        self, result: ResolutionResult, failures: RetrievalFailures | None
    ) -> ResolutionResult:
        """Attach the failures of a search to its result."""
        if failures is None or not failures.reasons:
            return result
        result = result.model_copy()
        result._pack_failures = ((self._pack_id or "unknown", failures.reasons),)
        if result._cause is None and failures.error is not None:
            result._cause = Cause(failures.error)
        return result

    def _sources_for(self, context: ResolutionContext) -> list[CandidateSource]:
        """Return the sources to run, in order.

        An unaccented mention already has its owners, which one source links.
        Another entity's code, name or acronym that equals the text as typed is
        then no rival, so the other literal sources are left out. Text search
        still runs, since it can show that a generic name is ambiguous. A pack
        without a linking source resolves the text as typed.
        """
        if (
            isinstance(context, _SpanContext)
            and context.detected_names
            and any(source._links_detected_names for source in self._sources)
        ):
            return [
                source
                for source in self._sources
                if source._links_detected_names or source.tier not in LITERAL_TIERS
            ]
        return self._sources

    def _decide(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        trace: TraceSink,
        *,
        truncated: MatchTier | None,
    ) -> ResolutionResult:
        """Decide on scored candidates, without those with another number or word.

        A direction counts as a number does. They are not rivals of the others,
        because it says that they are not meant. They stay in the list, behind the
        others. An agency of another country than the context names is no rival either,
        if the text is only part of its name. The arguments are those of
        :meth:`_decide_among`.
        """
        others = self._with_another_part(query, candidates)
        elsewhere = [
            c
            for c in candidates
            if self._decision_policy._is_elsewhere(c.entity_id, context)
        ]
        for entity_id in self._partial_names(query, context, elsewhere):
            others.setdefault(entity_id, ReasonCode.PARTIAL_NAME)
        if others.get(candidates[0].entity_id) is ReasonCode.PARTIAL_NAME:
            verdict = self._verdict(
                query, context, candidates, NullTraceSink(), truncated=truncated
            )
            if verdict.status is ResolutionStatus.NO_MATCH:
                others = {}  # It has too low a score to need another reason.
        if not others:
            return self._decide_among(
                query, context, candidates, trace, truncated=truncated
            )
        rest = [c for c in candidates if c.entity_id not in others]
        if rest:
            result = self._decide_among(
                query, context, rest, trace, truncated=truncated
            )
        elif truncated is not None:
            result = _INCOMPLETE_EVIDENCE_RESULT
        else:
            result = ResolutionResult(status=ResolutionStatus.NO_MATCH)
        listed = [
            build_candidate_summary(c) for c in candidates if c.entity_id in others
        ]
        update: dict[str, Any] = {"candidates": (*result.candidates, *listed)}
        if (
            result.status is ResolutionStatus.NO_MATCH
            and candidates[0].entity_id in others
        ):
            # A near miss describes the best candidate.
            reason = others[candidates[0].entity_id]
            emit_decision(trace, ResolutionStatus.NO_MATCH, reason=reason)
            update = {
                "candidates": (*listed, *result.candidates),
                "score": candidates[0].scores.calibrated_score,
                "reasons": (reason,),
            }
        update["candidates"] = update["candidates"][:DEFAULT_TOP_K_RESULTS]
        result = result.model_copy(update=update)
        result._rejected_ids |= others.keys()
        return result

    def _lacks_country(
        self,
        query: Query,
        context: ResolutionContext,
        result: ResolutionResult,
        candidates: list[Candidate],
    ) -> bool:
        """Whether the answer matched by a name that bodies in other countries have.

        In an ambiguous result, every candidate that has the name must be such a body.
        A code or an entity ID belongs to one body, whatever its name.
        """
        if ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons:
            return False
        listed = {c.entity_id for c in result.candidates}
        found = [
            c
            for c in candidates
            if c.entity_id == result.entity_id
            or (
                result.is_ambiguous
                and c.entity_id in listed
                and (
                    candidate_reported_tier(c) in EXACT_TIERS or spelling_correction(c)
                )
            )
        ]
        if not found or any(
            candidate_reported_tier(c) is MatchTier.EXACT_CODE for c in found
        ):
            return False
        matches = {c.entity_id: spelling_correction(c) for c in found}
        store = self._require_store()
        entities = store.bulk_get_entities([*matches])
        return len(entities) == len(matches) and all(
            self._decision_policy._lacks_country(
                correction.texts if correction else name_keys(query),
                entities[entity_id],
                context=context,
                store=store,
            )
            for entity_id, correction in matches.items()
        )

    def _with_another_part(
        self, query: Query, candidates: list[Candidate]
    ) -> dict[str, ReasonCode]:
        """Map inexact candidates with another number, direction or word to the reason.

        Text search finds only names that hold every word typed, so another word can
        only be in a match by similarity or in a correction. A correction that puts a
        word in the place of another one is a weak one, which still competes.
        """
        normalized = query.normalized.normalized
        typed = with_capital_letters(normalized, query.raw_text)
        inexact = [
            c for c in candidates if candidate_reported_tier(c) not in LITERAL_TIERS
        ]
        found = {
            c.entity_id: ReasonCode.PARTIAL_NAME
            for c in inexact
            if is_spelling_correction(c) and adds_word(typed, c)
        }
        similar = {
            c.entity_id
            for c in inexact
            if candidate_reported_tier(c) is MatchTier.FUZZY
            and not is_spelling_correction(c)
        }
        has_part = has_number_or_direction(normalized)
        judged = [c.entity_id for c in inexact] if has_part else [*similar]
        if not judged:
            return found
        entities = self._require_store().bulk_get_entities(judged)
        for entity_id, entity in entities.items():
            names = (entity.canonical_name_norm, *(n.value_norm for n in entity.names))
            if has_part and (part := replaced_part(normalized, names)):
                found[entity_id] = _REPLACED[part]
            elif entity_id in similar and all(
                other_word(typed, name) for name in names
            ):
                found[entity_id] = ReasonCode.PARTIAL_NAME
        return found

    def _decide_among(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        trace: TraceSink,
        *,
        truncated: MatchTier | None,
    ) -> ResolutionResult:
        """Decide on scored candidates, without accepting one that must be refused.

        A weak spelling correction and a name of which the text is only a part are
        refused. They still count as rivals. The result is no match when one wins,
        or when it ties only with others like it, and it stays the first candidate.
        When a partial name wins, an acceptable candidate can be the answer instead.
        The result is ambiguous when a refused candidate ties with an acceptable one,
        which is then listed before it. Every result that rests on an inexact match
        records the refused candidates.

        Args:
            query: The query, normalized for this pack.
            context: Resolution context for the call.
            candidates: Every scored candidate, best first.
            trace: Trace sink for the call.
            truncated: Strongest tier whose evidence was cut off, if any.
        """
        result = self._verdict(query, context, candidates, trace, truncated=truncated)
        if (
            result.status not in (ResolutionStatus.RESOLVED, ResolutionStatus.AMBIGUOUS)
            or ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons
        ):
            return result

        leader = next(
            (c for c in candidates if c.entity_id == result.entity_id), candidates[0]
        )
        if result.is_resolved and candidate_reported_tier(leader) in LITERAL_TIERS:
            return result  # No caller can prefer a weaker match to it.
        typed = with_capital_letters(query.normalized.normalized, query.raw_text)
        weak = {c.entity_id for c in candidates if is_weak_correction(typed, c)}
        partial = self._partial_names(
            query, context, [c for c in candidates if c.entity_id not in weak]
        )
        refused = partial | weak
        if not refused or (result.is_resolved and leader.entity_id not in refused):
            # ``min_tier`` can drop the winner. No refused match may replace it.
            result = result.model_copy()
            result._rejected_ids = frozenset(refused)
            return result

        # Words that are part of a name as typed are not misspelt, so the "Republic of
        # Cabo" of "Republic of Cabo Verde" is not corrected to "Republic of Cuba".
        misspelt = is_spelling_correction(leader)
        others = [
            c
            for c in candidates
            if c.entity_id not in refused
            and (misspelt or not is_spelling_correction(c))
        ]
        if result.entity_id in partial and others:
            found = self._verdict(
                query, context, others, NullTraceSink(), truncated=truncated
            )
            if found.is_resolved or found.is_ambiguous:
                ahead = {c.entity_id for c in found.candidates}
                parts = [c for c in result.candidates if c.entity_id not in ahead]
                found = found.model_copy(
                    update={"candidates": (*found.candidates, *parts)}
                )
                found._rejected_ids = frozenset(refused)
                return found

        if result.is_ambiguous:
            # Leave out the other refused candidates to see what the leader ties with.
            rivals = [
                c for c in candidates if c is leader or c.entity_id not in refused
            ]
            tie = self._verdict(
                query, context, rivals, NullTraceSink(), truncated=truncated
            )
            if tie.entity_id not in refused:
                # A long list may have cut off what the leader ties with.
                listed = [c for c in tie.candidates if c.entity_id not in refused]
                listed += [c for c in result.candidates if c.entity_id in refused]
                update = {"candidates": tuple(listed[: len(result.candidates)])}
                result = result.model_copy(update=update)
                result._rejected_ids = frozenset(refused)
                return result

        reason = (
            ReasonCode.PARTIAL_NAME
            if leader.entity_id in partial
            else ReasonCode.WEAK_SPELLING_CORRECTION
        )
        emit_decision(trace, ResolutionStatus.NO_MATCH, reason=reason)
        rejected = result.model_copy(
            update={
                "status": ResolutionStatus.NO_MATCH,
                "entity_id": None,
                "score": candidates[0].scores.calibrated_score,
                "reasons": (reason,),
            }
        )
        rejected._rejected_ids = frozenset(refused)
        rejected._part_of_several = result.is_ambiguous and leader.entity_id in partial
        return rejected

    def _other_owners(
        self, query: Query, leader: Candidate, candidates: list[Candidate]
    ) -> list[Candidate]:
        """Return the other candidates of its type that share the text as a name with *leader*.

        Text search ranks the owners of "Congo" by how long their names are, which does
        not tell which is meant. Without exact matching, nothing else shows the tie.
        """
        store = self._require_store()
        named = {
            entity_id
            for key in name_keys(query)
            for entity_id in store.lookup_name_exact(key)
        }
        if leader.entity_id not in named or len(named) == 1:
            return []
        types = store.entity_types_by_id(named)
        return [
            c
            for c in candidates
            if c is not leader and types.get(c.entity_id) == types.get(leader.entity_id)
        ]

    def _partial_names(
        self, query: Query, context: ResolutionContext, candidates: list[Candidate]
    ) -> set[str]:
        """Return the candidates that the text, or its correction, does not identify.

        A candidate found by a complete name that it does not have is not judged. It
        is the successor of the entity with that name.
        """
        texts: dict[str, Sequence[str]] = {}
        complete: set[str] = set()
        for candidate in candidates:
            correction = spelling_correction(candidate)
            if derive_candidate_match_tier(candidate) not in _INEXACT_TIERS:
                if correction is None:
                    continue
                complete.add(candidate.entity_id)
            texts[candidate.entity_id] = (
                correction.texts if correction else name_keys(query)
            )
        if not texts:
            return set()
        store = self._require_store()
        entities = store.bulk_get_entities(list(texts))
        return {
            entity_id
            for entity_id, entity in entities.items()
            if not (
                entity_id in complete
                and {name.value_norm for name in entity.names}.isdisjoint(
                    texts[entity_id]
                )
            )
            and not any(
                self._decision_policy._text_identifies(
                    text,
                    entity,
                    typed=query.normalized.normalized,
                    context=context,
                    store=store,
                )
                for text in texts[entity_id]
            )
        }

    def _verdict(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        trace: TraceSink,
        *,
        truncated: MatchTier | None,
    ) -> ResolutionResult:
        """Apply the evidence check and the pack's policy."""
        if truncated is not None and truncation_blocks_decision(
            truncated,
            derive_candidate_match_tier(candidates[0]),
            ranked_by_score=True,
        ):
            emit_decision(
                trace,
                ResolutionStatus.AMBIGUOUS,
                reason=ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,
            )
            return _INCOMPLETE_EVIDENCE_RESULT

        result = self._decision_policy.decide(
            query=query,
            context=context,
            candidates=candidates,
            trace=trace,
        )
        if result.is_resolved:
            leader = next(c for c in candidates if c.entity_id == result.entity_id)
            if candidate_reported_tier(leader) not in LITERAL_TIERS and (
                others := self._other_owners(query, leader, candidates)
            ):
                result = ResolutionResult(
                    status=ResolutionStatus.AMBIGUOUS,
                    candidates=tuple(map(build_candidate_summary, [leader, *others])),
                    reasons=(ReasonCode.AMBIGUOUS_LOW_GAP,),
                )
        emit_decision(trace, result.status)
        return result
