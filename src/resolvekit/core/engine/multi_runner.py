"""Multi-pack pipeline runner for cross-domain resolution."""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from datetime import date
from functools import cached_property
from itertools import islice, zip_longest
from typing import Final, Literal

from resolvekit.core._retrieval_health import record_retrieval_failure
from resolvekit.core.engine import _stages
from resolvekit.core.engine.interfaces import (
    _TIMEOUT_RESULT,
    ConfidenceBand,
    DecisionPolicy,
    PipelineResult,
)
from resolvekit.core.engine.loaded_groups import LoadedGroups
from resolvekit.core.engine.name_lookup import has_user_alias_hit, holds_exact_name
from resolvekit.core.engine.router import AutoRouter, Router, RoutingDecision
from resolvekit.core.engine.runner import PipelineRunner
from resolvekit.core.engine.settle import StoredText
from resolvekit.core.engine.suggest_rank import SuggestCandidate
from resolvekit.core.engine.tier_utils import (
    EXACT_TIERS,
    MAX_RESULT_CANDIDATES,
    build_candidate_summary,
    candidate_reported_tier,
    is_spelling_correction,
    match_strength,
    match_tier_rank,
    truncation_blocks_decision,
)
from resolvekit.core.explain import NullTraceSink, TraceSink
from resolvekit.core.explain.events import EventType, TraceEvent
from resolvekit.core.explain.helpers import emit_pipeline_error, trace_enabled
from resolvekit.core.linking import BaseNormalizer, Normalizer
from resolvekit.core.linking.exact_code import check_deadline
from resolvekit.core.model import (
    Candidate,
    CandidateSummary,
    EntityRecord,
    MatchTier,
    Query,
    ReasonCode,
    RefinementHint,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.model.query import _SpanContext
from resolvekit.core.registry import DomainPack
from resolvekit.core.store import EntityStore
from resolvekit.core.store.store_view import StoreView
from resolvekit.core.util.normalization import NormalizationError, TextNormalizer

# Cross-pack ambiguity threshold - when top results from different packs
# are within this gap, we return AMBIGUOUS
CROSS_PACK_AMBIGUITY_GAP: Final[float] = 0.1

# Maximum candidates to take from each pack when interleaving
MAX_CANDIDATES_PER_PACK: Final[int] = 3

# Maximum total candidates to return in ambiguous cross-pack results
MAX_AMBIGUOUS_CANDIDATES: Final[int] = 5

# Tiers that name an entity by its own code, name or acronym
_LITERAL_TIERS: Final = EXACT_TIERS | {MatchTier.ACRONYM}


def _is_exact(match: ResolutionResult | CandidateSummary) -> bool:
    """Whether the query as typed is a code or name of the match."""
    return match.match_tier in EXACT_TIERS and not match.is_spelling_correction


def _is_rejected(result: ResolutionResult) -> bool:
    """Whether the best match is a spelling correction of text that is too short."""
    return ReasonCode.WEAK_SPELLING_CORRECTION in result.reasons


def _matched_id(result: ResolutionResult) -> str | None:
    """The entity that the pack matched, even if it rejected the match."""
    return result.candidates[0].entity_id if _is_rejected(result) else result.entity_id


def _is_literal(match: ResolutionResult | CandidateSummary) -> bool:
    """Whether the query as typed is a code, name or acronym of the match."""
    return match.match_tier in _LITERAL_TIERS and not match.is_spelling_correction


# A place in capitals ranks behind a name, code or acronym in another pack and
# ahead of a spelling correction.
_YIELDING_STRENGTH: Final = (
    match_strength(MatchTier.ACRONYM, corrected=False)
    + match_strength(MatchTier.ACRONYM, corrected=True)
) / 2


def _may_reuse_code(result: ResolutionResult) -> bool:
    """Whether a result can stand for a code another pack placed out of scope.

    Only a literal match can, or a result whose missing evidence could hide one.
    """
    if ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons:
        tier = result._incomplete_tier or MatchTier.EXACT_CODE
        if tier in _LITERAL_TIERS:
            return True
    return _is_literal(result)


def _literal_matches(details: PipelineResult, *, ranked: bool) -> PipelineResult | None:
    """Return what a skipped pack may add beside a place in capitals.

    That is a match on the text as typed, or an error. Anything weaker would not
    have been found for the same name in title case.
    """
    if details.result.status is ResolutionStatus.ERROR:
        return details
    if not ranked:
        return details if _may_reuse_code(details.result) else None
    literal = [
        candidate
        for candidate in details.candidates or ()
        if _is_literal(build_candidate_summary(candidate))
    ]
    return PipelineResult(result=details.result, candidates=literal)


class MultiPackRunner:
    """Orchestrates multi-domain resolution.

    1. Routes query to target pack(s)
    2. Runs each pack's pipeline
    3. Merges results across packs
    4. Returns best result or AMBIGUOUS, or ERROR if a pack's pipeline failed
    """

    def __init__(
        self,
        router: Router,
        packs: dict[str, DomainPack],
        stores: dict[str, EntityStore],
        trace_sink: TraceSink | None = None,
        budget_per_pack: int = 20,
        pack_normalizers: dict[str, TextNormalizer] | None = None,
        pack_code_normalizers: dict[str, Normalizer] | None = None,
        *,
        use_prepared_normalization: bool = False,
        group_publishers: Mapping[str, str] | None = None,
    ) -> None:
        """Initialize MultiPackRunner.

        Args:
            router: Router to determine which packs to query
            packs: Mapping of pack_id to DomainPack instances
            stores: Mapping of pack_id to EntityStore instances
            trace_sink: Optional trace sink for event collection
            budget_per_pack: Maximum candidates per pack (default: 20)
            pack_normalizers: Per-pack text normalizers for domain-specific normalization
            pack_code_normalizers: Per-pack code normalizers (``merge_normalizer`` from
                each pack) used by ``normalize_code_value`` to match the builder's
                normalization at query time.
            group_publishers: Name to give as the publisher of the groups in each
                pack's user data. None gives the pack IDs.

        Raises:
            ValueError: If a pack has no corresponding store configured
        """
        self._router = router
        self._packs = packs
        self._stores = stores
        self._trace = trace_sink if trace_sink is not None else NullTraceSink()
        self._budget = budget_per_pack
        self.pack_normalizers = pack_normalizers if pack_normalizers is not None else {}
        self._use_prepared_normalization = use_prepared_normalization
        self._pack_code_normalizers: dict[str, Normalizer] = pack_code_normalizers or {}
        self._confidence_bands: dict[str, ConfidenceBand] = {}

        self.groups = LoadedGroups(stores, publishers=group_publishers)

        # Pre-build runners for each pack
        self._runners: dict[str, PipelineRunner] = {}
        for pack_id, pack in packs.items():
            if pack_id not in stores:
                raise ValueError(f"No store configured for pack '{pack_id}'")
            ordering_fn = getattr(pack, "candidate_ordering_key", None)
            hints = pack.routing_hints
            type_prefixes: frozenset[str] = (
                frozenset(hints.type_prefixes) if hints is not None else frozenset()
            )
            country_relation_prefixes: frozenset[str] = (
                frozenset(hints.country_relation_prefixes)
                if hints is not None
                else frozenset()
            )
            country_scoped_type_prefixes: frozenset[str] = (
                frozenset(hints.country_scoped_type_prefixes)
                if hints is not None
                else frozenset()
            )
            group_entity_types: frozenset[str] = getattr(
                pack, "group_entity_types", frozenset()
            )
            self._runners[pack_id] = PipelineRunner(
                trace_sink=self._trace,
                store=stores[pack_id],
                sources=pack.sources,
                constraints=pack.constraints,
                feature_extractor=pack.feature_extractor,
                scorer=pack.scorer,
                decision_policy=pack.decision_policy,
                budget=self._budget,
                pack_id=pack_id,
                candidate_ordering_key=ordering_fn if callable(ordering_fn) else None,
                code_normalizer=self._pack_code_normalizers.get(pack_id),
                group_entity_types=group_entity_types,
                type_prefixes=type_prefixes,
                country_relation_prefixes=country_relation_prefixes,
                country_scoped_type_prefixes=country_scoped_type_prefixes,
                groups=self.groups,
            )
            scorer = pack.scorer
            if scorer is not None and scorer.confidence_band is not None:
                self._confidence_bands[pack_id] = scorer.confidence_band

        # Collect country-scoped type prefixes across all packs for refinement hints.
        # A COUNTRY refinement hint is only actionable for these types, so
        # non-country domains (e.g. org) are excluded.
        all_country_scoped_type_prefixes: set[str] = set()
        for pack in packs.values():
            h = pack.routing_hints
            if h is not None:
                all_country_scoped_type_prefixes.update(h.country_scoped_type_prefixes)
        self._all_country_scoped_type_prefixes: frozenset[str] = frozenset(
            all_country_scoped_type_prefixes
        )
        self._view = StoreView(list(self._stores.items()))

    def warm(self) -> None:
        """Eagerly build all lazily-constructed source indexes across every pack runner."""
        for runner in self._runners.values():
            runner.warm()

    def close(self) -> None:
        """Close every pack's store."""
        for store in self._stores.values():
            store.close()

    def _decision_policies(self) -> dict[str, DecisionPolicy]:
        """Describe the same policy instances that make runtime decisions."""
        return {key: runner._decision_policy for key, runner in self._runners.items()}

    def apply_confidence_threshold(
        self, *, threshold: float, pack_ids: frozenset[str] | None = None
    ) -> bool:
        """Override supported policies in the selected packs, or all packs."""
        results = [
            runner.apply_confidence_threshold(threshold=threshold)
            for key, runner in self._runners.items()
            if pack_ids is None or key in pack_ids
        ]
        return any(results)

    @property
    def trace_sink(self) -> TraceSink:
        """Return the trace sink for event collection."""
        return self._trace

    @property
    def available_packs(self) -> frozenset[str]:
        """Return the set of valid pack IDs for explicit routing."""
        return frozenset(self._packs)

    def _pack_definition(self, pack_id: str) -> DomainPack | None:
        return self._packs.get(pack_id)

    def _accepts_parent(self, parent_id: str) -> bool:
        """Whether a constraint of a loaded pack can use *parent_id* without a record."""
        return any(
            _stages.accepts_parent(constraint, parent_id)
            for runner in self._runners.values()
            for constraint in runner._constraints
        )

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        """Fetch a fully hydrated entity record from any backing store."""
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
        """Normalize *value* for *system* using the owning pack's code normalizer.

        Walks the in-scope packs (``pack_filter`` when provided, otherwise all
        loaded packs) and returns the normalization from the first pack whose
        ``available_code_systems`` declares *system*.  Falls back to
        ``BaseNormalizer().normalize_code`` when no pack owns the system.

        This mirrors how ``pack_normalizers`` wires the text normalizer through
        the runner — the code normalizer is resolved per-domain so that
        content transforms (e.g. DUNS dash-strip in ``OrgNormalizer``) are
        applied on the query side exactly as they were on the build side.

        Args:
            system: Code system name (e.g., ``"iso3"``, ``"duns"``).
            value: Raw query value.
            pack_filter: When set, restrict pack search to those pack IDs.

        Returns:
            Normalized code value ready for a single ``lookup_code`` call.
        """
        candidate_ids = (
            pack_filter if pack_filter is not None else frozenset(self._runners)
        )
        for pack_id in candidate_ids:
            runner = self._runners.get(pack_id)
            if runner is None:
                continue
            if system in runner.available_code_systems:
                normalizer = self._pack_code_normalizers.get(pack_id)
                if normalizer is not None:
                    return normalizer.normalize_code(system, value)
                # Pack owns the system but has no registered code normalizer —
                # fall through to the default below.
                break
        return BaseNormalizer().normalize_code(system, value)

    def lookup_code(
        self,
        system: str,
        value_norm: str,
        *,
        pack_filter: frozenset[str] | None = None,
    ) -> list[str]:
        """Look up entity IDs by code across all (or filtered) backing stores.

        Args:
            system: Code system name (e.g., "iso2").
            value_norm: Already-normalized lookup value.
            pack_filter: When set, restrict the lookup to those pack ids. None
                aggregates across every loaded pack (current behaviour).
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
        """Return (pack_id, entity_id) pairs for a code lookup across stores.

        Deduplicates by entity_id; the first store (in load order) that holds a
        given entity supplies its pack attribution.
        """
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
    ) -> tuple[list[tuple[str | None, str]], bool]:
        candidates = [
            runner
            for pack_id, runner in sorted(self._runners.items())
            if (pack_filter is None or pack_id in pack_filter)
            and system in runner.available_code_systems
        ]
        # A stored short CIK stays authoritative across packs: the padded
        # fallback runs only when no pack holds the key as given.
        for pad in (False, True) if system == "sec:cik" else (True,):
            matches: dict[str, tuple[str | None, str]] = {}
            filtered = False
            for runner in candidates:
                hits, pack_filtered = runner._exact_code_matches(
                    system,
                    value,
                    context,
                    pack_filter=pack_filter,
                    deadline=deadline,
                    pad=pad,
                )
                filtered |= pack_filtered
                for hit in hits:
                    matches.setdefault(hit[1], hit)
            if matches or filtered:
                break
        return [matches[entity_id] for entity_id in sorted(matches)], filtered

    def resolve(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        """Resolve query across domain packs.

        Args:
            query: The resolution query
            context: Resolution context with hints and constraints
            trace_sink: Optional per-call trace sink (falls back to self._trace)
            deadline: Absolute monotonic deadline; returns ERROR/TIMEOUT if exceeded
                before entering a pack's runner.

        Returns:
            ResolutionResult with explicit status (RESOLVED, AMBIGUOUS, NO_MATCH, or ERROR).
            The status is ERROR if any pack that ran returned ERROR, whatever the
            other packs found.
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
        _allowed: frozenset[tuple[str | None, str]] | None = None,
    ) -> PipelineResult:
        """Resolve query across domain packs, returning full pipeline data.

        Args:
            query: The resolution query
            context: Resolution context with hints and constraints
            trace_sink: Optional per-call trace sink (falls back to self._trace)
            deadline: Absolute monotonic deadline; returns ERROR/TIMEOUT if exceeded
                before entering a pack's runner.

        Returns:
            PipelineResult with result and full candidate list
        """
        return self._run(
            query,
            context,
            trace_sink=trace_sink,
            deadline=deadline,
            _ranked=_ranked,
            _allowed=_allowed,
        )

    def _run(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
        _ranked: bool = False,
        _allowed: frozenset[tuple[str | None, str]] | None = None,
        _names_in: frozenset[str] | None = None,
    ) -> PipelineResult:
        """Internal implementation: run resolution and return a PipelineResult.

        *_names_in* looks the text up as a stored name in exactly these packs.
        """
        trace = trace_sink if trace_sink is not None else self._trace
        tracing = trace_enabled(trace)
        try:
            if _names_in is not None:
                decision = RoutingDecision(
                    target_packs=sorted(_names_in), reason="Name from a matcher"
                )
            elif isinstance(context, _SpanContext):
                decision = RoutingDecision(
                    target_packs=[context.detected_pack], reason="Detected mention"
                )
            else:
                decision = self._router.route(query, context)
            target_packs = decision.target_packs
            if _allowed is not None:
                if query.domains:
                    target_packs = sorted(query.domains)
                elif not context.entity_types:
                    target_packs = sorted(self._runners)

            routed = list(target_packs)
            named = (
                self._packs_naming(query, context, routed) if _names_in is None else []
            )
            reason = decision.reason
            if named:
                target_packs = sorted([*target_packs, *named])
                reason = f"{reason}; exact name in {', '.join(named)}"

            if tracing:
                trace.emit(
                    TraceEvent(
                        event_type=EventType.DECIDED,
                        source="router",
                        data={
                            "target_packs": list(target_packs),
                            "confidence": decision.confidence,
                            "reason": reason,
                        },
                    )
                )

            results: dict[str, ResolutionResult] = {}
            candidates_by_pack: dict[str, list[Candidate]] = {}
            failures: list[tuple[str, tuple[ReasonCode, ...]]] = []
            pack_normalizations: list[tuple[str, str]] = []

            for pack_id in (
                self._packs_to_run(target_packs, candidates_by_pack, query, context)
                if _names_in is None
                else target_packs
            ):
                if deadline is not None and time.monotonic() >= deadline:
                    return PipelineResult(result=_TIMEOUT_RESULT, candidates=None)

                if pack_id not in self._runners:
                    failures.append((pack_id, (ReasonCode.INTERNAL_ERROR,)))
                    if tracing:
                        trace.emit(
                            TraceEvent(
                                event_type=EventType.ERROR,
                                source="multi_runner",
                                data={
                                    "error": f"Router returned unknown pack_id: {pack_id}"
                                },
                            )
                        )
                    continue

                try:
                    pack_query = self._query_for_pack(pack_id, query)
                except NormalizationError:
                    continue
                matched_key = pack_query.normalized.normalized
                pack_normalizations.append((pack_id, matched_key))
                if tracing:
                    trace.emit(
                        TraceEvent(
                            event_type=EventType.QUERY_NORMALIZED,
                            source=pack_id,
                            data={"normalized_text": matched_key},
                        )
                    )

                runner = self._runners[pack_id]
                if _ranked:
                    allowed = None
                    if _allowed is not None:
                        ids = {
                            entity_id
                            for scope, entity_id in _allowed
                            if scope is None or scope == pack_id
                        }
                        if not ids:
                            continue
                        store = self._stores[pack_id]
                        allowed = frozenset(store.entity_types_by_id(ids))
                        if not allowed:
                            continue
                    run_result = runner.resolve_detailed(
                        pack_query,
                        context,
                        trace_sink=trace,
                        deadline=deadline,
                        _ranked=True,
                        _allowed=allowed,
                    )
                elif _names_in is not None:
                    run_result = runner.resolve_detailed(
                        pack_query,
                        context,
                        trace_sink=trace,
                        deadline=deadline,
                        _names_only=True,
                    )
                else:
                    run_result = runner.resolve_detailed(
                        pack_query,
                        context,
                        trace_sink=trace,
                        deadline=deadline,
                    )
                if pack_id not in target_packs:
                    run_result = _literal_matches(run_result, ranked=_ranked)
                    if run_result is None:
                        continue
                results[pack_id] = run_result.result
                if run_result.result.status is ResolutionStatus.ERROR:
                    failures.append((pack_id, run_result.result.reasons))
                else:
                    failures.extend(run_result.result._pack_failures)
                if run_result.candidates:
                    candidates_by_pack[pack_id] = run_result.candidates

            if _ranked:
                ranked = [
                    (pack_id, candidate)
                    for pack_id, hits in candidates_by_pack.items()
                    for candidate in hits
                ]
                yielding = {
                    pack_id
                    for pack_id, hits in candidates_by_pack.items()
                    if hits[0]._place_in_capitals
                    and self._may_yield(pack_id, map(build_candidate_summary, hits))
                }
                ranked.sort(
                    key=lambda item: self._candidate_sort_key(
                        item, yields=item[0] in yielding
                    )
                )
                candidates = [candidate for _, candidate in ranked]
                result = ResolutionResult(status=ResolutionStatus.NO_MATCH)
                result._pack_failures = tuple(failures)
                return PipelineResult(result=result, candidates=candidates)

            if _names_in is not None:
                named = routed
            elif query.domains:
                routed, named = self._split_by_shape(query, context, routed)
            answered = {result.entity_id for result in results.values()}
            for pack_id in named:
                result = results.get(pack_id)
                if (
                    result is not None
                    and result._named_after not in answered
                    and self._stands_in(result, query, context, routed)
                ):
                    del results[pack_id]

            merged_result, winning_pack_id = self._merge_results(
                results, trace, context
            )

            if failures:
                merged_result = merged_result.model_copy()
                merged_result._pack_failures = tuple(failures)

            winning_candidates = self._find_winning_candidates(
                merged_result, candidates_by_pack, winning_pack_id
            )
            details = PipelineResult(
                result=merged_result,
                candidates=winning_candidates,
                pack_id=winning_pack_id,
            )
            details._set_pack_normalizations(tuple(pack_normalizations))
            return details

        except Exception as e:
            emit_pipeline_error(trace, e)
            error_result = ResolutionResult(
                status=ResolutionStatus.ERROR,
                reasons=(ReasonCode.INTERNAL_ERROR,),
            )
            return PipelineResult(result=error_result, candidates=None)

    def _query_for_pack(self, pack_id: str, query: Query) -> Query:
        """Normalize *query* the way *pack_id* stores its names."""
        normalizer = self.pack_normalizers.get(pack_id)
        if normalizer is None:
            return query
        surface = (
            query.normalized.normalized
            if self._use_prepared_normalization
            else query.raw_text
        )
        normalized = normalizer.normalize_with_original(surface)
        if normalized.original != query.raw_text:
            normalized = normalized.model_copy(update={"original": query.raw_text})
        return query.model_copy(update={"normalized": normalized})

    def _router_guessed(self, query: Query, context: ResolutionContext) -> bool:
        """Whether the packs were chosen by the shape of the text alone.

        A custom router, a requested domain or type and a detected mention are
        choices the caller made, and stay as they are.
        """
        return not (
            type(self._router) is not AutoRouter
            or query.domains
            or context.entity_types
            or isinstance(context, _SpanContext)
        )

    def _packs_to_run(
        self,
        target_packs: list[str],
        found: dict[str, list[Candidate]],
        query: Query,
        context: ResolutionContext,
    ) -> Iterator[str]:
        """Yield the routed packs, then the skipped ones that a place asks for.

        A place in capitals gives way to a code, name or acronym in any other
        pack, so every pack has to be asked. *found* fills up while the routed
        packs run.
        """
        yield from target_packs
        if self._router_guessed(query, context) and any(
            hits[0]._place_in_capitals for hits in found.values()
        ):
            yield from sorted(self._runners.keys() - set(target_packs))

    def _packs_naming(
        self, query: Query, context: ResolutionContext, routed: list[str]
    ) -> list[str]:
        """Return packs the heuristic router skipped that hold *query* as a name.

        ``AutoRouter`` judges the shape of the text, so it can skip the pack that
        owns the name.
        """
        if not self._router_guessed(query, context):
            return []
        named = []
        for pack_id, store in self._stores.items():
            if pack_id in routed or pack_id not in self._runners:
                continue
            try:
                if holds_exact_name(store, self._query_for_pack(pack_id, query)):
                    named.append(pack_id)
            except NormalizationError:
                continue
            except Exception:
                # Run the pack, so that its pipeline reports the failing store.
                named.append(pack_id)
        return named

    def _split_by_shape(
        self, query: Query, context: ResolutionContext, requested: list[str]
    ) -> tuple[list[str], list[str]]:
        """Split the packs of ``domain=`` as routing without it would.

        The first list holds the packs that the shape of the text selects. The
        second holds those that ``AutoRouter`` would have skipped.
        """
        unscoped = query.model_copy(update={"domains": None})
        if not self._router_guessed(unscoped, context):
            return requested, []
        guessed = set(self._router.route(unscoped, context).target_packs)
        return (
            [pack_id for pack_id in requested if pack_id in guessed],
            [pack_id for pack_id in requested if pack_id not in guessed],
        )

    def _stands_in(
        self,
        result: ResolutionResult,
        query: Query,
        context: ResolutionContext,
        routed: list[str],
    ) -> bool:
        """Whether a match only replaces the entity it is named after.

        "Russia" within Russia matches no place, since a country does not contain
        itself. The routed pack owns the name and the context ruled its entity
        out, so the agency reported as "Russia" is not what the text means.
        ``parent_ids`` asks for what belongs to the country, agencies included.
        """
        namesake = result._named_after
        if namesake is None or namesake in (context.parent_ids or ()):
            return False
        for pack_id in routed:
            store = self._stores.get(pack_id)
            if store is None:
                continue
            try:
                key = self._query_for_pack(pack_id, query).normalized.normalized
                if namesake in store.lookup_name_exact(key):
                    return True
            except Exception:
                continue  # The pack's own pipeline reported the failing store.
        return False

    # ------------------------------------------------------------------
    # Lookups for custom matchers
    # ------------------------------------------------------------------

    def packs_in_scope(
        self, query: Query, context: ResolutionContext
    ) -> frozenset[str]:
        """Return the packs whose entities the row may match.

        ``domain=``, a detected mention and a custom router restrict them.
        Automatic routing only judges the shape of the text, so it does not.
        """
        available = frozenset(self._runners)
        if isinstance(context, _SpanContext):
            return available & {context.detected_pack}
        if type(self._router) is not AutoRouter:
            return available & set(self._router.route(query, context).target_packs)
        return available & query.domains if query.domains else available

    def stored_text(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        deadline: float | None = None,
    ) -> StoredText:
        """Return the owners that the selected exact matching finds for a row."""
        found = []
        for pack_id in sorted(self.packs_in_scope(query, context)):
            try:
                pack_query = self._query_for_pack(pack_id, query)
            except NormalizationError:
                continue
            found.append(
                self._runners[pack_id]._stored_text(
                    pack_query, context, deadline=deadline
                )
            )
        return StoredText(
            tuple(owner for stored in found for owner in stored.owners),
            any(stored.hidden_code for stored in found),
        )

    def find_id(
        self, entity_id: str, packs: frozenset[str], *, deadline: float | None = None
    ) -> list[tuple[str, str]]:
        """Return each of *packs* that holds the entity, paired with its ID.

        Raises:
            TimeoutError: If a lookup has to start after *deadline*.
        """
        found = []
        for pack_id, store in self._stores.items():
            if pack_id not in packs:
                continue
            check_deadline(deadline)
            if store.get_entity(entity_id) is not None:
                found.append((pack_id, entity_id))
        return found

    def find_name(
        self,
        query: Query,
        context: ResolutionContext,
        packs: frozenset[str],
        *,
        break_tie: Callable[[ResolutionResult], ResolutionResult],
        deadline: float | None = None,
    ) -> list[tuple[str, str]]:
        """Return the entities that *query* names, by the built-in name rules.

        Those rules put a country before an agency named after it. A tie they
        leave open returns every owner. A pack without exact matching has no such
        rules, so every owner of the name counts.

        Raises:
            RuntimeError: If a pack fails.
            TimeoutError: If *deadline* passes.
        """
        ruled = frozenset(p for p in packs if self._runners[p]._finds_names)
        found: list[tuple[str, str]] = []
        for pack_id in sorted(packs - ruled):
            try:
                key = self._query_for_pack(pack_id, query).normalized.normalized
            except NormalizationError:
                continue
            check_deadline(deadline)
            owners = self._stores[pack_id].lookup_name_exact(key)
            found += [(pack_id, entity_id) for entity_id in owners]
        if not ruled:
            return found
        result = self._run(
            query,
            context,
            trace_sink=NullTraceSink(),
            deadline=deadline,
            _names_in=ruled,
        ).result
        check_deadline(deadline)
        if result.status is ResolutionStatus.ERROR or result._pack_failures:
            raise RuntimeError("A domain failed to look up a name from a matcher")
        result = break_tie(result)
        if result.is_resolved and result.pack_id and result.entity_id:
            return [*found, (result.pack_id, result.entity_id)]
        return found + [
            (summary.pack_id or result.pack_id or "", summary.entity_id)
            for summary in (*result.candidates, *result._unlisted_exact)
            if _is_exact(summary)
        ]

    def retain_in_scope(
        self,
        query: Query,
        context: ResolutionContext,
        found: Iterable[tuple[str, str]],
        *,
        deadline: float | None = None,
    ) -> list[tuple[str, str]]:
        """Keep the entities that pass the row's hard filters, one pack for each.

        Raises:
            TimeoutError: If a filter has to start after *deadline*.
        """
        by_pack: dict[str, list[str]] = {}
        for pack_id, entity_id in found:
            by_pack.setdefault(pack_id, []).append(entity_id)
        kept: dict[str, str] = {}
        for pack_id, entity_ids in by_pack.items():
            try:
                pack_query = self._query_for_pack(pack_id, query)
            except NormalizationError:
                pack_query = query
            for entity_id in self._runners[pack_id]._retain(
                pack_query, context, entity_ids, deadline=deadline
            ):
                kept.setdefault(entity_id, pack_id)
        return [(pack_id, entity_id) for entity_id, pack_id in kept.items()]

    # ------------------------------------------------------------------
    # suggest_prefix — autocomplete path (bypasses resolution pipeline)
    # ------------------------------------------------------------------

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
        """Return a ranked list of suggest candidates across all loaded packs.

        Collects each pack's literal matches, re-normalizing the query per pack
        (mirroring the resolve loop), then merges the results: deduplicates by
        entity_id (first-store-in-load-order wins attribution), sorts by
        ``suggest_rank.sort_key``, and truncates to ``top_k``. Fuzzy matches rank
        below every literal one, so packs are only asked for them when the
        literal matches of all packs hold fewer than ``top_k`` entities.

        Each pack is asked for ``top_k * 3`` candidates so the merge has enough
        headroom to surface globally-top entries that might be ranked lower in
        their own pack.

        MUST NOT reuse ``_merge_results``, ``_normalize_confidence``, or
        ``_build_ambiguous_result`` — the cascade comparator is pack-agnostic.

        Args:
            query_norm: Already-normalized prefix (callers may supply the
                global-normalizer form; this method re-normalizes per pack).
            top_k: Maximum number of candidates to return.
            entity_type_prefixes: Optional entity type filter.
            fuzzy: Fuzzy policy propagated to each pack.
            deadline: Absolute ``time.monotonic()`` deadline; checks after each
                pack's fan-out and returns partial rather than raising.
            pack_filter: When set, only query packs whose ID is in this set
                (mirrors the resolve loop's domain routing).

        Returns:
            Sorted ``list[SuggestCandidate]``, at most ``top_k`` entries.
        """
        from resolvekit.core.engine.suggest_rank import sort_key

        pool_per_pack = top_k if len(self._runners) == 1 else top_k * 3

        # Literal matches of all in-scope packs (load order preserved).
        packs: list[tuple[PipelineRunner, str, dict[str, SuggestCandidate]]] = []

        for pack_id, runner in self._runners.items():
            # Skip packs excluded by the domain/pack filter.
            if pack_filter is not None and pack_id not in pack_filter:
                continue

            if deadline is not None and time.monotonic() >= deadline:
                record_retrieval_failure(ReasonCode.TIMEOUT)
                break

            # Re-normalize the query for this pack when a pack-specific
            # normalizer is registered (mirrors the resolve loop).
            pack_query_norm = query_norm
            if pack_id in self.pack_normalizers:
                try:
                    pack_query_norm = self.pack_normalizers[pack_id].normalize(
                        query_norm
                    )
                except NormalizationError:
                    pass
                except Exception:
                    record_retrieval_failure()

            literals = runner._suggest_literals(
                query_norm=pack_query_norm,
                top_k=pool_per_pack,
                entity_type_prefixes=entity_type_prefixes,
                deadline=deadline,
            )
            packs.append((runner, pack_query_norm, literals))

        all_candidates: list[SuggestCandidate] = []
        literal_ids = {entity_id for _, _, found in packs for entity_id in found}
        if fuzzy == "never" or len(literal_ids) >= top_k:
            for _, _, literals in packs:
                all_candidates.extend(literals.values())
        else:
            for runner, pack_query_norm, literals in packs:
                all_candidates.extend(
                    runner._suggest_fuzzy(
                        literals,
                        query_norm=pack_query_norm,
                        top_k=pool_per_pack,
                        entity_type_prefixes=entity_type_prefixes,
                        fuzzy=fuzzy,
                        deadline=deadline,
                    )
                )

        all_candidates.sort(key=sort_key)
        unique: dict[str, SuggestCandidate] = {}
        for candidate in all_candidates:
            unique.setdefault(candidate.entity_id, candidate)
            if len(unique) >= top_k:
                break
        return list(unique.values())

    def _find_winning_candidates(
        self,
        merged_result: ResolutionResult,
        candidates_by_pack: dict[str, list[Candidate]],
        winning_pack_id: str | None,
    ) -> list[Candidate] | None:
        """Return the winning pack's list or join details in summary order."""
        if merged_result.status == ResolutionStatus.RESOLVED and winning_pack_id:
            return candidates_by_pack.get(winning_pack_id)

        candidates_by_identity = {
            (pack_id, candidate.entity_id): candidate
            for pack_id, candidates in candidates_by_pack.items()
            for candidate in candidates
        }
        summary_pack_id = winning_pack_id or merged_result.pack_id
        matched: list[Candidate] = []
        for summary in merged_result.candidates:
            pack_id = summary.pack_id or summary_pack_id
            if pack_id is not None:
                candidate = candidates_by_identity.get((pack_id, summary.entity_id))
            else:
                # With no routed pack, only an unambiguous ID may supply evidence.
                matches = [
                    full
                    for (_, entity_id), full in candidates_by_identity.items()
                    if entity_id == summary.entity_id
                ]
                visible_count = sum(
                    s.entity_id == summary.entity_id for s in merged_result.candidates
                )
                candidate = matches[0] if len(matches) == visible_count == 1 else None
            if candidate is not None:
                matched.append(candidate)
        return matched or None

    def _merge_results(
        self,
        results: dict[str, ResolutionResult],
        trace: TraceSink,
        context: ResolutionContext,
    ) -> tuple[ResolutionResult, str | None]:
        """Merge results from multiple packs.

        A failed pack could have held a better match or a tie, so its error is the
        merged result. If several packs failed, the first error is returned. The
        failure of a pack without the requested ``entity_types`` is left out when
        another pack answered.

        Args:
            results: Mapping of pack_id to resolution results
            trace: Trace sink for event collection

        Returns:
            Tuple of (merged ResolutionResult, winning pack_id or None)
        """
        if not results:
            return (
                ResolutionResult(
                    status=ResolutionStatus.NO_MATCH,
                    reasons=(ReasonCode.NO_CANDIDATES,),
                ),
                None,
            )

        failed_packs = [
            pack_id
            for pack_id, result in results.items()
            if result.status is ResolutionStatus.ERROR
        ]
        if failed_packs:
            if trace_enabled(trace):
                trace.emit(
                    TraceEvent(
                        event_type=EventType.ERROR,
                        source="multi_runner",
                        data={"failed_packs": failed_packs},
                    )
                )
            if len(failed_packs) == len(results):
                return results[failed_packs[0]], failed_packs[0]
            for pack_id in failed_packs:
                if self._may_hold_types(pack_id, context):
                    return results[pack_id], pack_id
            results = {p: r for p, r in results.items() if p not in failed_packs}

        # Single pack → return directly
        if len(results) == 1:
            pack_id = next(iter(results))
            return results[pack_id], pack_id

        return self._merge_multiple_results(results, context)

    def _may_hold_types(self, pack_id: str, context: ResolutionContext) -> bool:
        """Whether a pack can hold the requested entity types.

        A type that no pack declares could be in any pack. A pack that declares no
        types, or that it holds others, could hold any type.
        """
        hints = self._packs[pack_id].routing_hints
        if (
            not context.entity_types
            or hints is None
            or hints.holds_other_types
            or not hints.type_prefixes
        ):
            return True
        prefixes = {name.split(".")[0] for name in context.entity_types}
        return not prefixes <= self.available_entity_types or not prefixes.isdisjoint(
            hints.type_prefixes
        )

    def _merge_multiple_results(
        self,
        results: dict[str, ResolutionResult],
        context: ResolutionContext,
    ) -> tuple[ResolutionResult, str | None]:
        """Merge results when multiple packs ran and none failed.

        A pack that rejected a weak correction still competes, so its rejection
        does not make another pack's entity the match.

        Args:
            results: Results of the packs, none of them an error

        Returns:
            Tuple of (best result or AMBIGUOUS, winning pack_id or None)
        """
        contenders = [
            (pack_id, result)
            for pack_id, result in results.items()
            if result.is_resolved or result.is_ambiguous or _is_rejected(result)
        ]
        code_packs = [
            pack_id for pack_id, result in results.items() if result._code_out_of_scope
        ]
        if code_packs:
            contenders = [
                (pack_id, result)
                for pack_id, result in contenders
                if pack_id in code_packs or _may_reuse_code(result)
            ]
        if not contenders:
            pack_id, result = min(
                (
                    (pack_id, result)
                    for pack_id, result in results.items()
                    if not code_packs or pack_id in code_packs
                ),
                key=self._near_miss_sort_key,
            )
            return result, pack_id

        yielding = [
            item
            for item in contenders
            if any(self._yields_to(item, winner) for _, winner in contenders)
        ]
        merged, winner = self._settle(contenders, yielding, context)
        places = [item for item in yielding if item[1]._place_in_capitals]
        if places:
            others = [item for item in yielding if item not in places]
            merged = merged.model_copy()
            merged._before_yield, _ = self._settle(contenders, others, context)
        return merged, winner

    def _settle(
        self,
        contenders: list[tuple[str, ResolutionResult]],
        yielding: list[tuple[str, ResolutionResult]],
        context: ResolutionContext,
    ) -> tuple[ResolutionResult, str | None]:
        """Merge the contenders that do not yield, and keep the others in view."""
        merged, winner = self._merge_contenders(
            [item for item in contenders if item not in yielding], context
        )
        # Entities that own the name but lost to a resolved match stay visible.
        beaten = contenders if merged.is_resolved else yielding
        namesakes = [
            summary
            for pack_id, result in beaten
            if pack_id != winner
            for summary in self._with_pack(pack_id, result.candidates)
            if _is_exact(summary)
        ]
        if namesakes:
            merged = merged.model_copy(
                update={
                    "candidates": (*merged.candidates, *namesakes)[
                        :MAX_RESULT_CANDIDATES
                    ]
                }
            )
        return merged, winner

    def _yields_to(
        self, item: tuple[str, ResolutionResult], other: ResolutionResult
    ) -> bool:
        """Whether a match gives way to *other*, which owns the name before it.

        A place named by text in capitals gives way to an organization with that
        name or acronym: "IRENA" is the agency before it is a town.

        "Russia" names the country before the agency reported as "Russia". When
        the text is no exact name of the other entity, the text that found it must
        name the match too: "Thailande" does, and "DANIDA" read as Denmark does
        not.
        """
        pack_id, result = item
        if (
            result._place_in_capitals
            and other is not result
            and result.match_tier is MatchTier.EXACT_NAME
        ):
            matches = (*result.candidates, *result._unlisted_exact)
            return _is_literal(other) and self._may_yield(pack_id, matches)
        other_id = _matched_id(other)
        if result._named_after is None or other_id != result._named_after:
            return False
        named = [
            s for s in result.candidates if _is_exact(s) or s.is_spelling_correction
        ]
        if any(self._has_user_alias_hit(pack_id, s) for s in named):
            return False  # The caller gave the agency this name on purpose.
        if _is_exact(other):
            return True
        owners = {s.entity_id for s in named}
        store = self._stores[pack_id]
        return any(
            not owners.isdisjoint(store.lookup_name_exact(evidence.matched_value))
            for summary in other.candidates
            if summary.entity_id == other_id
            for evidence in summary.top_evidence
            if evidence.matched_value is not None
        )

    def _may_yield(self, pack_id: str, matches: Iterable[CandidateSummary]) -> bool:
        """Whether no exact match rests on an alias the caller added on purpose."""
        return not any(
            _is_exact(match) and self._has_user_alias_hit(pack_id, match)
            for match in matches
        )

    def _merge_contenders(
        self,
        contenders: list[tuple[str, ResolutionResult]],
        context: ResolutionContext,
    ) -> tuple[ResolutionResult, str | None]:
        """Pick the strongest contender, or report the ones that tie with it."""
        if len(contenders) == 1:
            pack_id, result = contenders[0]
            return result, pack_id
        ranked = sorted(contenders, key=self._result_sort_key)
        if any(
            ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons
            and truncation_blocks_decision(
                result._incomplete_tier or MatchTier.EXACT_CODE,
                ranked[0][1].match_tier,
                corrected=ranked[0][1].is_spelling_correction,
            )
            for _, result in ranked
        ):
            return self._build_ambiguous_result(ranked, context), None

        # A user's exact alias can be a homonym of a code in another domain.
        # Do not let the confidence calibration silently choose between the
        # two. Shipped aliases are curated against shipped codes, so they
        # leave the code result alone.
        for code_pack, code in ranked:
            if not code.is_resolved or code.match_tier != MatchTier.EXACT_CODE:
                continue
            conflicts = [
                (pack, result)
                for pack, result in ranked
                if pack != code_pack
                and any(
                    candidate.entity_id != code.entity_id
                    and candidate.match_tier == MatchTier.EXACT_NAME
                    and self._has_user_alias_hit(pack, candidate)
                    for candidate in result.candidates
                    if result.entity_id is None
                    or candidate.entity_id == result.entity_id
                )
            ]
            if conflicts:
                return self._build_ambiguous_result(
                    [(code_pack, code), *conflicts], context
                ), None

        leading = ranked[0]
        pack_id, result = leading
        tier, neg_confidence, _ = self._result_sort_key(leading)
        competing = [leading]
        for item in ranked[1:]:
            _, other = item
            other_tier, other_neg_confidence, _ = self._result_sort_key(item)
            # Negative when the other pack is the more confident one.
            gap = other_neg_confidence - neg_confidence
            both_exact = _is_exact(result) and _is_exact(other)
            if not result.is_ambiguous and other.is_ambiguous:
                # Only an ambiguity at least as strong can unsettle a match.
                competes = gap <= 0
            elif tier == other_tier:
                competes = gap < CROSS_PACK_AMBIGUITY_GAP
            elif result.is_ambiguous and not other.is_ambiguous:
                competes = both_exact or gap < 0
            else:
                # Weaker resolved hits lose to stronger ones.
                competes = both_exact and other.is_ambiguous and gap <= 0
            if competes:
                competing.append(item)
        if len(competing) == 1 or all(_is_rejected(r) for _, r in competing):
            return result, pack_id
        return self._build_ambiguous_result(competing, context), None

    def _has_user_alias_hit(self, pack_id: str, candidate: CandidateSummary) -> bool:
        """Return whether *candidate* matched on an alias that is user data."""
        return has_user_alias_hit(candidate, self._stores[pack_id])

    def _normalize_confidence(self, pack_id: str, raw_confidence: float) -> float:
        """Normalize pack-specific confidence to a comparable scale using declared bands."""
        band = self._confidence_bands.get(pack_id)
        if band is None:
            return raw_confidence  # No band declared — use raw score

        # Piecewise linear normalization: map pack-specific bands to standard ranges.
        # Each tuple is (floor_threshold, target_start, target_size, ceiling).
        segments = [
            (band.high_confidence_floor, 0.85, 0.15, 1.0),
            (band.medium_confidence_floor, 0.6, 0.25, band.high_confidence_floor),
            (band.low_confidence_floor, 0.3, 0.3, band.medium_confidence_floor),
        ]

        for floor, target_start, target_size, ceiling in segments:
            if raw_confidence >= floor:
                range_size = ceiling - floor
                t = (raw_confidence - floor) / range_size if range_size > 0 else 0
                return target_start + t * target_size

        # Below low floor
        if band.low_confidence_floor > 0:
            return raw_confidence * (0.3 / band.low_confidence_floor)
        return 0.0

    def _result_sort_key(
        self, item: tuple[str, ResolutionResult]
    ) -> tuple[float, float, str]:
        """Order strongest tiers and normalized confidence first, with stable pack ties."""
        pack_id, result = item
        confidence = result.confidence
        if confidence is None and result.is_ambiguous:
            confidence = max(
                (
                    candidate.confidence or 0.0
                    for candidate in result.candidates
                    if candidate.match_tier == result.match_tier
                ),
                default=0.0,
            )
        return (
            -match_strength(result.match_tier, corrected=result.is_spelling_correction),
            -self._normalize_confidence(pack_id, confidence or 0.0),
            pack_id,
        )

    def _near_miss_sort_key(
        self, item: tuple[str, ResolutionResult]
    ) -> tuple[float, bool, bool, float, str]:
        """Order the unmatched result with the most confident candidate first.

        Without a confidence, a specific reason comes before the candidates, which
        are only spelling suggestions.
        """
        pack_id, result = item
        strength, neg_confidence, _ = self._result_sort_key(item)
        generic = (
            result.confidence is None and ReasonCode.NO_CANDIDATES in result.reasons
        )
        return (neg_confidence, generic, not result.candidates, strength, pack_id)

    def _candidate_sort_key(
        self, item: tuple[str, Candidate], *, yields: bool
    ) -> tuple[float, float, str]:
        """Order pooled candidates the way ``_result_sort_key`` orders verdicts.

        *yields* says that names in this pack give way, as in ``_yields_to``.
        """
        pack_id, candidate = item
        tier = candidate_reported_tier(candidate)
        strength = match_strength(tier, corrected=is_spelling_correction(candidate))
        if yields and tier is MatchTier.EXACT_NAME:
            strength = min(strength, _YIELDING_STRENGTH)
        return (
            -strength,
            -self._normalize_confidence(pack_id, candidate.scores.calibrated_score),
            pack_id,
        )

    def _build_ambiguous_result(
        self,
        resolved_results: list[tuple[str, ResolutionResult]],
        context: ResolutionContext,
    ) -> ResolutionResult:
        """Build ambiguous result by interleaving candidates from multiple packs.

        Packs take turns in order of match strength. Exact matches come first,
        so weaker hits cannot push out an entity that owns the name. A pack that
        rejected a weak correction comes last. Up to
        MAX_CANDIDATES_PER_PACK candidates from each pack fill what is left.

        Args:
            resolved_results: List of (pack_id, result) tuples

        Returns:
            AMBIGUOUS result with interleaved candidates
        """
        sorted_results = sorted(
            resolved_results,
            key=lambda item: (_is_rejected(item[1]), *self._result_sort_key(item)),
        )

        # Interleave candidates round-robin style
        interleaved = list(
            islice(
                self._interleave_candidates(sorted_results),
                MAX_AMBIGUOUS_CANDIDATES,
            )
        )

        hints: list[RefinementHint] = []
        if not context.entity_types:
            hints.append(RefinementHint.ENTITY_TYPES)
        if not context.country and self._any_candidate_matches_country_scoped_prefix(
            interleaved
        ):
            hints.append(RefinementHint.COUNTRY)

        strongest = sorted_results[0][1]

        reasons = (ReasonCode.AMBIGUOUS_DOMAIN_COLLISION,)
        if any(
            ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons
            for _, result in sorted_results
        ):
            reasons = (ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE, *reasons)

        merged = ResolutionResult(
            status=ResolutionStatus.AMBIGUOUS,
            candidates=tuple(interleaved),
            match_tier=strongest.match_tier,
            is_spelling_correction=strongest.is_spelling_correction,
            reasons=reasons,
            refinement_hints=tuple(hints),
        )
        merged._rejected_ids = frozenset().union(
            *(result._rejected_ids for _, result in sorted_results)
        )
        listed = {(item.pack_id, item.entity_id) for item in interleaved}
        merged._unlisted_exact = tuple(
            summary
            for pack_id, result in sorted_results
            for summary in self._with_pack(
                pack_id, (*result.candidates, *result._unlisted_exact)
            )
            if _is_exact(summary) and (summary.pack_id, summary.entity_id) not in listed
        )
        merged._incomplete_tier = max(
            (
                result._incomplete_tier or MatchTier.EXACT_CODE
                for _, result in sorted_results
                if ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons
            ),
            key=match_tier_rank,
            default=None,
        )
        # A group preference can later promote one of these candidates. Retain
        # only its pack-qualified score, bounded by the visible preview.
        if any(result._calibrated_scores for _, result in sorted_results):
            visible = {
                (item.pack_id, item.entity_id, item.confidence) for item in interleaved
            }
            merged._calibrated_scores = tuple(
                score
                for _, result in sorted_results
                for score in result._calibrated_scores
                if score in visible
            )
        return merged

    def _any_candidate_matches_country_scoped_prefix(
        self, candidates: list[CandidateSummary]
    ) -> bool:
        """Return True when any candidate's entity_type is country-scoped.

        Uses the aggregate ``_all_country_scoped_type_prefixes`` across all loaded
        packs, so a COUNTRY refinement hint is only offered when at least one
        candidate belongs to a type for which country context is actionable.
        """
        if not self._all_country_scoped_type_prefixes:
            return False
        for candidate in candidates:
            if not candidate.entity_type:
                continue
            for prefix in self._all_country_scoped_type_prefixes:
                if candidate.entity_type.startswith(f"{prefix}.") or (
                    candidate.entity_type == prefix
                ):
                    return True
        return False

    def _interleave_candidates(
        self, sorted_results: list[tuple[str, ResolutionResult]]
    ) -> Iterator[CandidateSummary]:
        """Yield every exact match round-robin by pack, then the best others."""
        exact = []
        others = []
        for pack_id, result in sorted_results:
            summaries = self._with_pack(pack_id, result.candidates)
            exact.append([s for s in summaries if _is_exact(s)])
            others.append(
                [s for s in summaries[:MAX_CANDIDATES_PER_PACK] if not _is_exact(s)]
            )
        for lists in (exact, others):
            for turn in zip_longest(*lists):
                yield from (summary for summary in turn if summary is not None)

    @staticmethod
    def _with_pack(
        pack_id: str, summaries: tuple[CandidateSummary, ...]
    ) -> list[CandidateSummary]:
        """Name the pack on summaries that do not carry one."""
        return [
            s if s.pack_id is not None else s.model_copy(update={"pack_id": pack_id})
            for s in summaries
        ]

    # -------------------------------------------------------------------------
    # ResolverBackend introspection methods
    # -------------------------------------------------------------------------

    @property
    def available_entity_types(self) -> frozenset[str]:
        """Return all entity type prefixes declared across loaded packs."""
        types: set[str] = set()
        for pack in self._packs.values():
            hints = pack.routing_hints
            if hints is not None:
                types.update(hints.type_prefixes)
        return frozenset(types)

    @cached_property
    def available_code_systems(self) -> frozenset[str]:
        """Return all code systems available across loaded stores."""
        return frozenset().union(
            *(runner.available_code_systems for runner in self._runners.values())
        )

    @cached_property
    def available_attributes(self) -> frozenset[str]:
        """Return the names of all entity attributes in the loaded stores."""
        return frozenset().union(
            *(runner.available_attributes for runner in self._runners.values())
        )

    def get_reverse_relations(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: date | None = None,
    ) -> list[str]:
        """Return entity IDs that have a relation of relation_type pointing to entity_id.

        Aggregates across all loaded stores and returns a sorted, deduplicated list.

        Args:
            entity_id: Target entity ID (the group or subject of the relation).
            relation_type: Relation type to filter by (e.g. "member_of").
            as_of: When provided, only includes relations active on that date.
        """
        return sorted(
            self._view.get_reverse_relations(
                entity_id=entity_id, relation_type=relation_type, as_of=as_of
            )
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
        found = self._view.bulk_get_reverse_relations(
            entity_ids=entity_ids, relation_type=relation_type, as_of=as_of
        )
        return {target_id: sorted(sources) for target_id, sources in found.items()}

    def get_relations_as_of(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: date,
    ) -> frozenset[str]:
        """Return the set of target entity IDs for a relation active on as_of.

        Unions results across all loaded stores.

        Args:
            entity_id: Source entity ID.
            relation_type: Relation type to filter by.
            as_of: Reference date for the temporal filter.
        """
        return self._view.get_relations_as_of(
            entity_id=entity_id, relation_type=relation_type, as_of=as_of
        )

    def list_entities_by_type(
        self,
        *,
        entity_type: str,
    ) -> list[EntityRecord]:
        """Return all entities with the given entity_type across loaded stores.

        Args:
            entity_type: Entity type string to filter by (e.g. "org.igo").
        """
        return self._view.list_entities_by_type(entity_type=entity_type)

    def get_pack_group_types(
        self,
        *,
        pack_id: str,
    ) -> frozenset[str]:
        """Return the group entity types declared by the given pack.

        Returns an empty frozenset when the pack is not loaded or declares none.

        Args:
            pack_id: Pack identifier (e.g. "geo", "org").
        """
        pack = self._packs.get(pack_id)
        if pack is None:
            return frozenset()
        return getattr(pack, "group_entity_types", frozenset())

    def lookup_pack_id(self) -> str | None:
        """Return None — multi-pack runners do not resolve to a single pack ID."""
        return None

    def store_for_domain(self, domain: str) -> EntityStore:
        """Return the EntityStore for *domain*.

        Checks for an exact key match first, then falls back to the first store
        whose pack ID starts with *domain* (e.g. ``"geo"`` matches ``"geo_v2"``).

        Args:
            domain: Domain pack ID (e.g. ``"geo"`` or ``"org"``).

        Raises:
            ValueError: If *domain* is empty or no store is found for it.
        """
        if not domain:
            raise ValueError("store_for_domain requires a non-empty domain pack ID")
        if domain in self._stores:
            return self._stores[domain]
        if domain not in self._packs:
            for pack_id, store in self._stores.items():
                if pack_id.startswith(domain):
                    return store
        raise ValueError(
            f"Cannot find EntityStore for domain '{domain}'. "
            f"Available packs: {list(self._stores)}"
        )

    def lookup_name_exact(
        self,
        *,
        value: str,
        pack_filter: frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Return (pack_id, entity_id) pairs matching the given name exactly.

        Fans across all (or filtered) stores and deduplicates by entity_id,
        preserving pack attribution for the first store that reports each entity.

        Args:
            value: Normalized name value to look up.
            pack_filter: When set, restrict lookup to those pack IDs.
        """
        return self._view.lookup_name_exact(value=value, pack_filter=pack_filter)
