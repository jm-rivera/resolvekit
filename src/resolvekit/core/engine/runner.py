"""Pipeline runner - the core resolution engine."""

from __future__ import annotations

import logging
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Hashable
from datetime import date
from functools import cached_property, lru_cache
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from resolvekit.core.engine.suggest_rank import SuggestCandidate

from resolvekit.core._retrieval_health import (
    NO_FAILURES,
    RetrievalFailures,
    record_retrieval_failure,
    retrieval_failures,
)
from resolvekit.core.engine import _stages
from resolvekit.core.engine.interfaces import (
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
from resolvekit.core.engine.loaded_groups import LoadedGroups
from resolvekit.core.engine.name_lookup import name_keys
from resolvekit.core.engine.settle import Owner, StoredText
from resolvekit.core.engine.tier_utils import (
    DEFAULT_BUDGET,
    EXACT_TIERS,
    build_candidate_summary,
    candidate_reported_tier,
    derive_candidate_match_tier,
    is_literal_exact,
    is_weak_correction,
    spelling_correction,
    truncation_blocks_decision,
)
from resolvekit.core.explain import NullTraceSink, TraceSink
from resolvekit.core.explain.events import EventType, TraceEvent
from resolvekit.core.explain.helpers import (
    emit_decision,
    emit_pipeline_error,
    trace_enabled,
)
from resolvekit.core.linking import BaseNormalizer, Normalizer
from resolvekit.core.linking.exact_code import check_deadline, lookup_exact_code
from resolvekit.core.linking.record_links import follow_successors
from resolvekit.core.linking.retired import RetiredRecords
from resolvekit.core.model import (
    Candidate,
    CandidateEvidence,
    EntityRecord,
    MatchTier,
    Query,
    ReasonCode,
    RefinementHint,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.model.query import NormalizedText, _SpanContext
from resolvekit.core.model.result import Cause
from resolvekit.core.store import EntityStore
from resolvekit.core.store.store_view import StoreView
from resolvekit.core.util.normalization import fold_for_match

logger = logging.getLogger(__name__)

# Each entry can hold every ID of the pack.
_ADMITTED_CACHE_MAX = 8


def _has_type(entity_type: str, prefixes: frozenset[str] | None) -> bool:
    """Whether *entity_type* is one of *prefixes* or nested below one."""
    return prefixes is None or any(
        entity_type == prefix or entity_type.startswith(f"{prefix}.")
        for prefix in prefixes
    )


# Tiers of the sources that look up the text as typed.
_LITERAL_TIERS = EXACT_TIERS | {MatchTier.ACRONYM}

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

_NO_CANDIDATES_RESULT = ResolutionResult(
    status=ResolutionStatus.NO_MATCH,
    reasons=(ReasonCode.NO_CANDIDATES,),
)

_FILTERED_RESULT = ResolutionResult(
    status=ResolutionStatus.NO_MATCH,
    reasons=(ReasonCode.FILTERED_BY_CONSTRAINT,),
)


class PipelineRunner:
    """The core resolution pipeline runner.

    Executes a resolution pipeline:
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
        group_entity_types: frozenset[str] = frozenset(),
        type_prefixes: frozenset[str] = frozenset(),
        country_relation_prefixes: frozenset[str] = frozenset(),
        country_scoped_type_prefixes: frozenset[str] = frozenset(),
        groups: LoadedGroups | None = None,
        retired: RetiredRecords | None = None,
    ) -> None:
        self._trace = trace_sink if trace_sink is not None else NullTraceSink()
        self._store = store
        self._sources = sources or []
        self.groups = groups or LoadedGroups(
            {pack_id or "": store} if store is not None else {}
        )
        self._constraints = [
            constraint.with_groups(self.groups)
            if isinstance(constraint, GroupConstraint)
            else constraint
            for constraint in constraints or ()
        ]
        empty_context = ResolutionContext()
        self._has_unchecked_scope = any(
            _stages.retrieval_scope(constraint, empty_context) is None
            for constraint in self._constraints
        )
        # The IDs that the filters of a context admit, with the filters still to apply.
        self._admitted_ids: dict[Hashable, tuple[frozenset[str], list[Constraint]]] = {}
        self._feature_extractor = feature_extractor
        self._scorer = scorer
        self._decision_policy = decision_policy
        self._budget = budget
        self._pack_id = pack_id
        self._candidate_ordering_key = candidate_ordering_key
        self._code_normalizer: Normalizer = (
            code_normalizer if code_normalizer is not None else BaseNormalizer()
        )
        self._group_entity_types = group_entity_types
        self._type_prefixes = type_prefixes
        self._country_relation_prefixes = country_relation_prefixes
        self._country_scoped_type_prefixes = country_scoped_type_prefixes
        from resolvekit.core.engine.enrichment import (
            ResultEnricher,
        )  # local to avoid circular

        self._enricher = ResultEnricher(
            store=store,
            sources=self._sources,
            pack_id=pack_id,
            candidate_ordering_key=candidate_ordering_key,
            country_scoped_type_prefixes=country_scoped_type_prefixes,
            country_relation_prefixes=country_relation_prefixes,
            context_keys=self.context_keys(),
        )
        self._view = StoreView(
            [(pack_id, store)] if store is not None else [], retired=retired
        )

    def warm(self) -> None:
        """Eagerly build all lazily-constructed source indexes.

        Calls ``_warm_from()`` on every candidate source. A source that raises during
        warm-up is silently skipped (debug-logged); it degrades to its normal
        lazy-build path. Safe to call concurrently — per-source build locks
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

    def close(self) -> None:
        """Close the underlying store."""
        if self._store is not None:
            self._store.close()

    @property
    def trace_sink(self) -> TraceSink:
        """Return the trace sink for event collection."""
        return self._trace

    @property
    def available_packs(self) -> frozenset[str]:
        """Return the valid pack IDs for this runner."""
        if self._pack_id is None:
            return frozenset()
        return frozenset({self._pack_id})

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        """Fetch a fully hydrated entity record from the configured store."""
        return self._view.get_entity(entity_id)

    def bulk_get_entities(self, entity_ids: list[str]) -> dict[str, EntityRecord]:
        """Fetch multiple entities by ID; missing IDs are omitted from the result."""
        return self._view.bulk_get_entities(entity_ids)

    def entity_types_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        """Return the type of each entity ``bulk_get_entities`` would return."""
        return self._view.entity_types_by_id(entity_ids)

    def canonical_names_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        """Return the name of each entity ``bulk_get_entities`` would return."""
        return self._view.canonical_names_by_id(entity_ids)

    def codes_by_id(self, entity_ids: set[str], system: str) -> dict[str, str]:
        """Return the code in *system* of each entity ``bulk_get_entities`` returns.

        Entities without such a code are left out.
        """
        return self._view.codes_by_id(entity_ids, system)

    def normalize_code_value(
        self, system: str, value: str, *, pack_filter: frozenset[str] | None = None
    ) -> str:
        """Normalize *value* for *system* using this runner's code normalizer.

        Single-pack runners delegate to the normalizer supplied at construction
        (defaulting to ``BaseNormalizer``).  ``pack_filter`` is accepted for
        interface compatibility but is ignored — a single-pack runner owns one
        normalizer regardless of filter.

        Args:
            system: Code system name (e.g., ``"iso3"``).
            value: Raw query value.
            pack_filter: Accepted for interface parity; unused here.

        Returns:
            Normalized code value.
        """
        return self._code_normalizer.normalize_code(system, value)

    def lookup_code(
        self,
        system: str,
        value_norm: str,
        *,
        pack_filter: frozenset[str] | None = None,
    ) -> list[str]:
        """Look up entity IDs by code system and normalized value.

        Args:
            system: Code system name (e.g., "iso2").
            value_norm: Already-normalized lookup value.
            pack_filter: When set, restrict the lookup to those pack ids. None
                aggregates across the runner's pack (current behaviour). The
                single-pack runner returns ``[]`` if its pack id is excluded.
        """
        return self._view.lookup_code(system, value_norm, pack_filter=pack_filter)

    def lookup_user_code(
        self,
        system: str,
        value_norm: str,
        *,
        pack_filter: frozenset[str] | None = None,
    ) -> list[str]:
        """Like ``lookup_code``, keeping only hits from user data.

        User data is every row outside resolvekit's shipped modules.
        """
        return self._view.lookup_code(
            system, value_norm, pack_filter=pack_filter, user_only=True
        )

    def lookup_code_attributed(
        self,
        *,
        system: str,
        value_norm: str,
        pack_filter: frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Return (pack_id, entity_id) pairs for a code lookup in this pack."""
        return self._view.lookup_code_attributed(
            system=system, value_norm=value_norm, pack_filter=pack_filter
        )

    def _exact_code_matches(
        self,
        system: str,
        value: str,
        context: ResolutionContext,
        *,
        pack_filter: frozenset[str] | None,
        deadline: float | None,
        pad: bool = True,
    ) -> tuple[list[tuple[str | None, str]], bool]:
        if pack_filter is not None and self._pack_id not in pack_filter:
            return [], False
        store = self._require_store()
        normalized, ids = lookup_exact_code(
            system,
            value,
            normalize=self._code_normalizer.normalize_code,
            lookup=self._view.lookup_code,
            deadline=deadline,
            pad=pad,
        )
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
            self._trace,
            constraints=self._constraints,
            store=store,
            deadline=deadline,
        )
        check_deadline(deadline)
        return [
            (self._pack_id, candidate.entity_id) for candidate in candidates
        ], not candidates

    # ------------------------------------------------------------------
    # Lookups for custom capabilities
    # ------------------------------------------------------------------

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
            if _stages.retrieval_scope(constraint, context) is not False
        ]

    def _stored_text(
        self, query: Query, context: ResolutionContext, *, deadline: float | None
    ) -> StoredText:
        """Look *query* up with the selected exact sources, within *context*.

        The number of owners is not limited, so a missing one is no owner.
        """
        store = self._require_store()
        trace = NullTraceSink()
        filters = self._hard_filters(context)
        scope = _stages.RetrievalScope(query, context, store, trace, filters, deadline)
        offered = False

        def retain(entity_ids: list[str]) -> list[str]:
            nonlocal offered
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
            NullTraceSink(),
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
                kept = _stages.admitted(constraint, context, entity_ids, store)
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
            named = _stages.named(constraint, query, context, store)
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

    # ------------------------------------------------------------------
    # ResolverBackend introspection methods (single-pack semantics)
    # ------------------------------------------------------------------

    @property
    def available_entity_types(self) -> frozenset[str]:
        """Return the entity type prefixes declared by this pack."""
        return self._type_prefixes

    @cached_property
    def available_code_systems(self) -> frozenset[str]:
        """Return all code systems available in this pack's store."""
        return self._view.available_code_systems()

    def context_keys(self, domains: frozenset[str] | None = None) -> frozenset[str]:
        """Return the fields of a context that this pack applies."""
        return frozenset().union(
            *(constraint.context_keys for constraint in self._constraints)
        )

    @cached_property
    def available_attributes(self) -> frozenset[str]:
        """Return the names of all entity attributes in this pack's store."""
        return self._view.available_attributes()

    def get_reverse_relations(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: date | None = None,
    ) -> list[str]:
        """Return entity IDs that have a relation of relation_type pointing to entity_id."""
        return self._view.get_reverse_relations(
            entity_id=entity_id, relation_type=relation_type, as_of=as_of
        )

    def bulk_get_reverse_relations(
        self,
        *,
        entity_ids: Collection[str],
        relation_type: str,
        as_of: date | None = None,
    ) -> dict[str, list[str]]:
        """Return what ``get_reverse_relations`` returns for each entity.

        Entities without any such relation are left out.
        """
        return self._view.bulk_get_reverse_relations(
            entity_ids=entity_ids, relation_type=relation_type, as_of=as_of
        )

    def get_relations_as_of(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: date,
    ) -> frozenset[str]:
        """Return the set of target entity IDs for a relation as of a given date."""
        return self._view.get_relations_as_of(
            entity_id=entity_id, relation_type=relation_type, as_of=as_of
        )

    def list_entities_by_type(
        self,
        *,
        entity_type: str,
    ) -> list[EntityRecord]:
        """Return all entities with the given entity_type in this pack's store."""
        return self._view.list_entities_by_type(entity_type=entity_type)

    def get_pack_group_types(
        self,
        *,
        pack_id: str,
    ) -> frozenset[str]:
        """Return the group entity types for the given pack.

        For a single-pack runner, returns the declared group_entity_types when
        pack_id matches; otherwise returns an empty frozenset.
        """
        if self._pack_id is None or pack_id != self._pack_id:
            return frozenset()
        return self._group_entity_types

    def lookup_pack_id(self) -> str | None:
        """Return this runner's pack ID (single-pack semantics)."""
        return self._pack_id

    def lookup_name_exact(
        self,
        *,
        value: str,
        pack_filter: frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Return (pack_id, entity_id) pairs matching the given name exactly.

        When pack_filter is provided and this runner's pack_id is not in it,
        returns an empty list.
        """
        return self._view.lookup_name_exact(value=value, pack_filter=pack_filter)

    def store_for_domain(self, domain: str) -> EntityStore:
        """Return the EntityStore for the given domain.

        A single-pack runner holds one store, so *domain* must equal its pack ID.

        Raises:
            ValueError: If the runner has no store or the domain doesn't match.
        """
        if self._store is None:
            raise ValueError(
                f"Cannot find EntityStore for domain '{domain}': runner has no store"
            )
        if self._pack_id is not None and self._pack_id == domain:
            return self._store
        raise ValueError(
            f"Cannot find EntityStore for domain '{domain}'. "
            f"Available packs: {[self._pack_id] if self._pack_id else []}"
        )

    # ------------------------------------------------------------------
    # suggest_prefix — autocomplete path (bypasses resolution pipeline)
    # ------------------------------------------------------------------

    @cached_property
    def _suggest_names_cache(self):
        """Keep capped automatic pools separate from explicitly unbounded ones."""
        from resolvekit.core.engine.suggest_rank import (
            FUZZY_AUTO_MAX_NAMES,
            FUZZY_DENYLIST_PREFIXES,
            FuzzyNameIndex,
            NameRow,
            collect_fuzzy_names,
        )

        store = self._require_store()

        def load(prefixes: frozenset[str] | None, auto: bool) -> list[NameRow] | None:
            limit = FUZZY_AUTO_MAX_NAMES if auto else None
            if auto and prefixes is None:
                # Exclude denylisted tiers before counting eligible names.
                try:
                    return collect_fuzzy_names(
                        store.iter_suggest_names(
                            entity_type_exclude_prefixes=FUZZY_DENYLIST_PREFIXES
                        ),
                        limit,
                    )
                except (NotImplementedError, TypeError):
                    pass  # Legacy stores may only support inclusion filters.
            try:
                return collect_fuzzy_names(
                    store.iter_suggest_names(entity_type_prefixes=prefixes), limit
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

    def suggest_prefix(
        self,
        *,
        query_norm: str,
        top_k: int,
        entity_type_prefixes: frozenset[str] | None = None,
        fuzzy: Literal["auto", "always", "never"] = "auto",
        deadline: float | None = None,
        pack_filter: frozenset[str] | None = None,
    ) -> list[SuggestCandidate]:
        """Return ranked suggest candidates for a normalized prefix.

        Literal matches come first (``_suggest_literals``). When they leave room,
        ``_suggest_fuzzy`` fills it. ``MultiPackRunner`` runs the two phases
        itself, because only the merged packs show whether there is room.

        MUST NOT call ``resolve_detailed()``, run feature extraction, the
        scorer, the decision policy, or ``_QueryCache``.

        Args:
            query_norm: Already-normalized prefix string.
            top_k: Maximum number of candidates to return.
            entity_type_prefixes: Optional entity type filter.
            fuzzy: Fuzzy policy — ``"auto"``, ``"always"``, or ``"never"``.
            deadline: Absolute ``time.monotonic()`` deadline; returns partial
                results on overrun rather than raising.
            pack_filter: Accepted for interface parity with
                ``MultiPackRunner.suggest_prefix``; ignored here since a
                single-pack runner owns exactly one pack.

        Returns:
            Sorted ``list[SuggestCandidate]``, at most ``top_k`` entries.
        """
        candidates = self._suggest_literals(
            query_norm=query_norm,
            top_k=top_k,
            entity_type_prefixes=entity_type_prefixes,
            deadline=deadline,
        )
        return self._suggest_fuzzy(
            candidates,
            query_norm=query_norm,
            top_k=top_k,
            entity_type_prefixes=entity_type_prefixes,
            fuzzy=fuzzy,
            deadline=deadline,
        )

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
        from resolvekit.core.engine import suggest_rank

        store = self._store
        if (
            not fold_for_match(query_norm)
            or store is None
            or entity_type_prefixes == frozenset()
        ):
            return {}

        pool = min(max(top_k * 5, 50), 500)
        covers_infix = store._suggest_prefix_covers_infix
        entities = (
            store._suggest_matches(query_norm, entity_type_prefixes, pool)
            if covers_infix
            else None
        )
        if entities is None:
            hits = store._search_suggest_prefix(query_norm, entity_type_prefixes, pool)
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
            entities = store._suggest_entities(
                list(dict.fromkeys(hit[0] for hit in hits)), query_norm
            )

        query_text = suggest_rank.match_text(query_norm)
        typed = suggest_rank.typed_text(query_norm)
        candidates: dict[str, SuggestCandidate] = {}
        for entity_id, entity in entities.items():
            if not _has_type(entity.entity_type, entity_type_prefixes):
                continue
            item = suggest_rank.lexical_candidate(
                entity_id,
                entity,
                query_text,
                typed=typed,
                pack_id=self._pack_id,
                store=store,
            )
            if item is not None:
                candidates[entity_id] = item
        return candidates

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
            Sorted candidates, at most ``top_k`` entries.
        """
        from resolvekit.core.engine import suggest_rank
        from resolvekit.core.engine.suggest_rank import (
            FUZZY_DENYLIST_PREFIXES,
            sort_key,
        )

        candidates = dict(literals)
        store = self._store
        auto_denied = entity_type_prefixes is not None and any(
            prefix == deny or prefix.startswith(f"{deny}.")
            for prefix in entity_type_prefixes
            for deny in FUZZY_DENYLIST_PREFIXES
        )
        if (
            store is not None
            and fold_for_match(query_norm)
            and entity_type_prefixes != frozenset()
            and len(literals) < top_k
            and (fuzzy == "always" or (fuzzy == "auto" and not auto_denied))
        ):
            names, choices, index = self._suggest_names_cache(
                entity_type_prefixes, fuzzy == "auto"
            )(deadline)
            if names and deadline is not None and time.monotonic() >= deadline:
                record_retrieval_failure(ReasonCode.TIMEOUT)
                names = []
            best: dict[str, suggest_rank.FuzzyMatch] = {}
            for match in suggest_rank.fuzzy_matches(
                query_norm, names, top_k=top_k, choices=choices, index=index
            ):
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
                    if _has_type(entity.entity_type, entity_type_prefixes):
                        candidates[entity_id] = best[entity_id].candidate(
                            prominence=entity.prominence,
                            pack_id=self._pack_id,
                            entity_type=entity.entity_type,
                            canonical_name=entity.canonical_name,
                            store=store,
                        )
                start = end

        return sorted(candidates.values(), key=sort_key)[:top_k]

    def resolve(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        """Run the resolution pipeline and return the final result.

        Use ``resolve_detailed()`` to retrieve the full ``PipelineResult``
        including candidates.
        """
        return self._run(
            query, context, trace_sink=trace_sink, deadline=deadline
        ).result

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

        # Helper to wrap result in PipelineResult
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
                query=query,
                retain_eligible=retain_eligible,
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
        budget = self._budget
        constraints = self._constraints
        feature_extractor = self._feature_extractor
        scorer = self._scorer

        token = retrieval_failures.set(NO_FAILURES)
        try:
            # Generate candidates from all primary sources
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

            # Merge evidence into Candidate objects (deduplicate by entity_id)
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

            # Run reranker sources that need existing candidates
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

            # Apply constraints (hard filters and soft enrichers)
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

            # Extract features and score candidates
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

            # Sort by calibrated score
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
            return _make_result(result, candidates)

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
                if source._links_detected_names or source.tier not in _LITERAL_TIERS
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
        if result.is_resolved and candidate_reported_tier(leader) in _LITERAL_TIERS:
            return result  # No caller can prefer a weaker match to it.
        typed = query.normalized.normalized
        weak = {
            c.entity_id
            for c in candidates
            if is_weak_correction(typed, c)
            and not self._starts_a_name(typed, c.entity_id)
        }
        partial = self._partial_names(
            query, [c for c in candidates if c.entity_id not in weak], leader
        )
        refused = partial | weak
        if not refused or (result.is_resolved and leader.entity_id not in refused):
            # ``min_tier`` can drop the winner. No refused match may replace it.
            result = result.model_copy()
            result._rejected_ids = frozenset(refused)
            return result

        others = [c for c in candidates if c.entity_id not in refused]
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
                "refinement_hints": (RefinementHint.DID_YOU_MEAN,),
            }
        )
        rejected._rejected_ids = frozenset(refused)
        rejected._part_of_several = result.is_ambiguous and leader.entity_id in partial
        return rejected

    def _partial_names(
        self, query: Query, candidates: list[Candidate], leader: Candidate
    ) -> set[str]:
        """Return the candidates that the text, or its correction, does not identify.

        When *leader* is one of them, the policy judges the others as runners-up. A
        candidate found by a complete name is not judged. It may be the successor of
        the entity with that name.
        """
        texts = {
            c.entity_id: correction.texts
            if (correction := spelling_correction(c))
            else name_keys(query)
            for c in candidates
            if derive_candidate_match_tier(c) in _INEXACT_TIERS
        }
        if not texts:
            return set()
        entities = self._require_store().bulk_get_entities(list(texts))

        def refused(*, runner_up: bool) -> set[str]:
            return {
                entity_id
                for entity_id, entity in entities.items()
                if not any(
                    self._decision_policy._text_identifies(
                        text,
                        (
                            entity.canonical_name_norm,
                            *(name.value_norm for name in entity.names),
                            *(code.value_norm for code in entity.codes),
                        ),
                        entity.entity_type,
                        typed=query.normalized.normalized,
                        runner_up=runner_up,
                    )
                    for text in texts[entity_id]
                )
            }

        partial = refused(runner_up=False)
        return refused(runner_up=True) if leader.entity_id in partial else partial

    def _starts_a_name(self, typed: str, entity_id: str) -> bool:
        """Tell whether *typed* is the start of a name of the entity.

        "swed" finds Sweden through its alias "swe", which hides that the text
        only lacks letters of "sweden".
        """
        entity = self._require_store().get_entity(entity_id)
        folded = fold_for_match(typed)
        return entity is not None and any(
            fold_for_match(name.value_norm).startswith(folded) for name in entity.names
        )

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
        emit_decision(trace, result.status)
        return result
