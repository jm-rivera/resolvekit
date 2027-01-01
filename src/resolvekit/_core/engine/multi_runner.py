"""Multi-pack pipeline runner for cross-domain resolution."""

from __future__ import annotations

import contextlib
import os
import re
import time
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from datetime import date
from functools import cache, cached_property, partial
from itertools import chain, compress, count, islice, pairwise, zip_longest
from typing import Final, Literal

from resolvekit._core._retrieval_health import record_retrieval_failure
from resolvekit._core.engine import _stages
from resolvekit._core.engine.interfaces import (
    _TIMEOUT_RESULT,
    DecisionPolicy,
    PipelineResult,
    ResolverBackend,
    ScoreBand,
)
from resolvekit._core.engine.loaded_groups import LoadedGroups
from resolvekit._core.engine.name_lookup import (
    has_user_alias_hit,
    is_short_word,
    name_keys,
)
from resolvekit._core.engine.name_match import NameMatching
from resolvekit._core.engine.pack_scopes import names_domain, scope_packs, types_from
from resolvekit._core.engine.runner import PipelineRunner
from resolvekit._core.engine.settle import Owner, StoredText
from resolvekit._core.engine.suggest_rank import SuggestCandidate
from resolvekit._core.engine.tier_utils import (
    LITERAL_TIERS,
    MAX_RESULT_CANDIDATES,
    SPELLING_EDITS_SIGNAL,
    SpellingCorrection,
    build_candidate_summary,
    candidate_reported_tier,
    is_exact,
    is_spelling_correction,
    match_strength,
    match_tier_rank,
    reported_tier,
    spelling_correction,
    truncation_blocks_decision,
)
from resolvekit._core.engine.validity import ruled_out_by_date
from resolvekit._core.entity_types import has_type
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.explain import NullTraceSink, TraceSink
from resolvekit._core.explain.events import EventType, TraceEvent
from resolvekit._core.explain.helpers import (
    emit_pipeline_error,
    trace_enabled,
)
from resolvekit._core.linking import BaseNormalizer, Normalizer
from resolvekit._core.linking.containment import AREA_TYPES, COUNTRY_TYPE
from resolvekit._core.linking.exact_code import check_deadline, lookup_exact_code
from resolvekit._core.model import (
    Candidate,
    CandidateSummary,
    EntityRecord,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.query import NormalizedText, _SpanContext
from resolvekit._core.model.result import Cause
from resolvekit._core.registry import DomainPack, RoutingHints
from resolvekit._core.store import EntityStore
from resolvekit._core.store.interface import union_unless_unknown
from resolvekit._core.store.store_view import StoreView
from resolvekit._core.util.name_forms import (
    name_and_short_name,
    other_forms,
    places_and_areas,
    unwrapped,
    without_country_label,
    without_end_stop,
    without_note_marks,
)
from resolvekit._core.util.name_words import are_initials, has_same_words
from resolvekit._core.util.normalization import (
    NormalizationError,
    TextNormalizer,
)

# Cross-pack ambiguity threshold - when top results from different packs
# are within this gap, we return AMBIGUOUS
CROSS_PACK_AMBIGUITY_GAP: Final[float] = 0.1

# Maximum candidates to take from each pack when interleaving
MAX_CANDIDATES_PER_PACK: Final[int] = 3

# Maximum total candidates to return in ambiguous cross-pack results
MAX_AMBIGUOUS_CANDIDATES: Final[int] = 5

# Reasons for refusing the best match
_REJECTIONS: Final = frozenset(
    {ReasonCode.WEAK_SPELLING_CORRECTION, ReasonCode.PARTIAL_NAME}
)


def _is_rejected(result: ResolutionResult) -> bool:
    """Whether the best match cannot be the answer, though it competes.

    It corrects the spelling of text that is too short, or the text is only part of
    its name.
    """
    return not _REJECTIONS.isdisjoint(result.reasons)


def _matched_id(result: ResolutionResult) -> str | None:
    """The entity that the pack matched, even if it rejected the match."""
    return result.candidates[0].entity_id if _is_rejected(result) else result.entity_id


_DEFAULT_NORMALIZER = TextNormalizer()
# The article of "the EU", before capitals only.
# A pack or None for any, and an entity ID.
type _Identity = tuple[str | None, str]
# How many candidates a ranked search returns at least.
_MOST_RANKED: Final = 20
_ARTICLE: Final = re.compile(r"^\s*[Tt]he\s+(?=[A-Z][A-Z.&-]*\s*$)")


def _is_literal(match: ResolutionResult | CandidateSummary) -> bool:
    """Whether the query as typed is a code, name or acronym of the match."""
    return match.match_tier in LITERAL_TIERS and not match.is_spelling_correction


def _with_text(query: Query, text: str) -> Query:
    normalized = NormalizedText(original=text, normalized=text.casefold())
    return query.model_copy(update={"raw_text": text, "normalized": normalized})


def _inside(context: ResolutionContext, areas: Iterable[Owner]) -> ResolutionContext:
    """Return *context* with *areas* as the parents."""
    parents = [area.entity_id for area in areas]
    return context.model_copy(update={"parent_ids": parents})


def _ids_of(owners: Iterable[Owner]) -> frozenset[tuple[str | None, str]]:
    return frozenset((owner.pack_id, owner.entity_id) for owner in owners)


def _packs_of(areas: Iterable[Iterable[Owner]]) -> frozenset[str]:
    return frozenset(owner.pack_id for named in areas for owner in named)


def _names_literally(result: ResolutionResult) -> bool:
    """Whether the query as typed is a code, name or acronym of any candidate."""
    return _is_literal(result) or any(map(_is_literal, result.candidates))


def _is_candidate(resolved: PipelineResult, other: PipelineResult) -> bool:
    """Whether the entity of *resolved* is a candidate of *other*."""
    return resolved.result.entity_id in {
        other.result.entity_id,
        *(candidate.entity_id for candidate in other.candidates or ()),
    }


def _one_or_ambiguous(found: Sequence[PipelineResult]) -> PipelineResult:
    """Return the result that *found* agree on, or one with the candidates of all."""
    first = found[0]
    entity_ids = {one.result.entity_id for one in found}
    if len(found) == 1 or (len(entity_ids) == 1 and None not in entity_ids):
        return first
    # One reading can find the record of another as a near miss, so the literal
    # match of a record counts.
    listed: dict[str, CandidateSummary] = {}
    kept: dict[str, Candidate] = {}
    for one in found:
        for summary in one.result.candidates:
            if summary.entity_id not in listed or _is_literal(summary):
                listed[summary.entity_id] = summary
        for candidate in one.candidates or ():
            if candidate.entity_id not in kept or _is_literal(
                build_candidate_summary(candidate)
            ):
                kept[candidate.entity_id] = candidate
    literal_first = sorted(listed.values(), key=lambda one: not _is_literal(one))
    return PipelineResult(
        result=first.result.model_copy(
            update={
                "status": ResolutionStatus.AMBIGUOUS,
                "entity_id": None,
                "score": None,
                "reasons": (ReasonCode.AMBIGUOUS_MULTIPLE_EXACT,),
                "candidates": tuple(literal_first)[:MAX_AMBIGUOUS_CANDIDATES],
            }
        ),
        candidates=list(kept.values()),
    )


def _marked_corrected(
    summary: CandidateSummary, other: ResolutionResult, match: ResolutionResult
) -> CandidateSummary:
    """Return a candidate of *other*, the result of the corrected text, as a correction.

    No score may exceed that of *match*, the result of the text as typed.
    """
    return summary.model_copy(
        update={
            "is_spelling_correction": True,
            "match_tier": reported_tier(None, corrected=True),
            "pack_id": summary.pack_id or other.pack_id,
            "score": min(summary.score or 0.0, match.score or 0.0),
        }
    )


def _as_ambiguous_correction(
    details: PipelineResult,
    winner: Candidate,
    found: PipelineResult,
    correction: SpellingCorrection,
) -> PipelineResult:
    """Return *details* as ambiguous between the candidates of the corrected text.

    Args:
        details: The match by a spelling correction.
        winner: Its candidate.
        found: The result of the corrected text.
        correction: The correction that *winner* rests on.
    """
    match, other = details.result, found.result
    listed = {c.entity_id: _marked_corrected(c, other, match) for c in other.candidates}
    listed |= {
        summary.entity_id: summary.model_copy(
            update={"pack_id": summary.pack_id or match.pack_id}
        )
        for summary in match.candidates
        if summary.entity_id == winner.entity_id
    }
    result = match.model_copy(
        update={
            "status": ResolutionStatus.AMBIGUOUS,
            "entity_id": None,
            "score": None,
            "pack_id": other.pack_id if other.pack_id == match.pack_id else None,
            "candidates": tuple(listed.values())[:MAX_RESULT_CANDIDATES],
            "reasons": other.reasons
            if other.is_ambiguous
            else (ReasonCode.AMBIGUOUS_LOW_GAP,),
        }
    )
    result._rejected_ids = other._rejected_ids
    result._disputed_ids = other._disputed_ids
    result._incomplete_tier = other._incomplete_tier
    result._candidate_preview_complete = other._candidate_preview_complete
    result._corrected_names = tuple(
        listed.get(owner.entity_id) or _marked_corrected(owner, other, match)
        for owner in (*other.candidates, *other._unlisted_exact)
        if is_exact(owner)
    )
    signal = {SPELLING_EDITS_SIGNAL: float(correction.edits)}
    candidates = [winner] + [
        candidate.model_copy(
            update={
                "sources": [
                    evidence.model_copy(
                        update={"signals": {**evidence.signals, **signal}}
                    )
                    for evidence in candidate.sources
                ]
            }
        )
        for candidate in found.candidates or ()
        if candidate.entity_id != winner.entity_id
    ]
    return PipelineResult(result=result, candidates=candidates, pack_id=result.pack_id)


# A place in capitals ranks behind a name, code or acronym in another pack and
# ahead of a spelling correction.
_YIELDING_STRENGTH: Final = (
    match_strength(MatchTier.ACRONYM, corrected=False)
    + match_strength(MatchTier.ACRONYM, corrected=True)
) / 2


def _words(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", text))


def _may_reuse_code(result: ResolutionResult) -> bool:
    """Whether a result can stand for a code another pack placed out of scope.

    Only a literal match can, or a result whose missing evidence could hide one.
    """
    if ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons:
        tier = result._incomplete_tier or MatchTier.EXACT_CODE
        if tier in LITERAL_TIERS:
            return True
    return _is_literal(result)


def scoped(
    runner: ResolverBackend, domains: frozenset[str] | None, context: ResolutionContext
) -> tuple[frozenset[str] | None, ResolutionContext]:
    """Return what ``MultiPackRunner.scoped`` does, or the arguments for a backend
    from outside the package.
    """
    if not isinstance(runner, MultiPackRunner):
        return domains, context
    return runner.scoped(domains, context)


class MultiPackRunner:
    """Orchestrates multi-domain resolution.

    1. Selects every pack, or those of the requested domains or types
    2. Runs each pack's pipeline
    3. Merges results across packs
    4. Returns best result or AMBIGUOUS, or ERROR if a pack's pipeline failed
    """

    def __init__(
        self,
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
        self._packs = packs
        self._stores = stores
        self._trace = trace_sink if trace_sink is not None else NullTraceSink()
        self._budget = budget_per_pack
        self.pack_normalizers = pack_normalizers if pack_normalizers is not None else {}
        self._use_prepared_normalization = use_prepared_normalization
        self._pack_code_normalizers: dict[str, Normalizer] = pack_code_normalizers or {}
        self._score_bands: dict[str, ScoreBand] = {}
        self._shown_ids: dict[tuple[str, frozenset[str]], frozenset[str]] = {}

        self.groups = LoadedGroups(stores, publishers=group_publishers)
        self._view = StoreView(list(stores.items()))

        self._runners: dict[str, PipelineRunner] = {}
        for pack_id, pack in packs.items():
            if pack_id not in stores:
                raise ValueError(f"No store configured for pack '{pack_id}'")
            # No check at registration requires a pack to have this method
            # or suggest_rules.
            ordering_fn = getattr(pack, "candidate_ordering_key", None)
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
                groups=self.groups,
                retired=self._view.retired,
                find_parent=self._view.get_entity,
                suggest_rules=getattr(pack, "suggest_rules", None),
            )
            scorer = pack.scorer
            if scorer is not None and scorer.score_band is not None:
                self._score_bands[pack_id] = scorer.score_band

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

    @property
    def trace_sink(self) -> TraceSink:
        """Return the trace sink for event collection."""
        return self._trace

    @property
    def available_packs(self) -> frozenset[str]:
        """Return the set of valid pack IDs for ``domain=``."""
        return frozenset(self._packs)

    def _pack_definition(self, pack_id: str) -> DomainPack | None:
        return self._packs.get(pack_id)

    @cached_property
    def _hints(self) -> dict[str, RoutingHints | None]:
        return {pack_id: pack.routing_hints for pack_id, pack in self._packs.items()}

    def scoped(
        self, domains: frozenset[str] | None, context: ResolutionContext
    ) -> tuple[frozenset[str] | None, ResolutionContext]:
        """Return the packs to search and the context to search them in.

        A pack can declare that some of its types belong to another domain too. A call
        for that domain searches those types in it, and the context keeps them to that.
        A context that is scoped already comes back as it is.
        """
        if context._scopes is not None:
            return domains, context
        if domains is None and not context.entity_types:
            return None, context
        domains, scopes = scope_packs(domains, context.entity_types or (), self._hints)
        return domains, context._with_scopes(scopes)

    def with_shared_types(self, kinds: frozenset[str]) -> frozenset[str]:
        """Add the types that belong to a domain which *kinds* names as a type."""
        return kinds.union(
            *(types_from(hints, kinds) for hints in self._hints.values())
        )

    def domain_names(self, kinds: Collection[str]) -> frozenset[str]:
        """Return those of *kinds* that are domains with types in a loaded pack."""
        return frozenset(
            kind
            for kind in kinds
            if any(
                names_domain(kind, hints) or types_from(hints, (kind,))
                for hints in self._hints.values()
            )
        )

    @staticmethod
    def _context_in(pack_id: str, context: ResolutionContext) -> ResolutionContext:
        """Return the context with the types that the call names in one pack.

        A guest has none, because ``_shown`` limits it. The types of a call also say
        how to read a short text and which filters to report, and those of a guest
        come from its declaration.
        """
        if context._scopes is None:
            return context
        types = None if context._is_guest(pack_id) else context._types_in(pack_id)
        return context.model_copy(update={"entity_types": types})

    def _shown(self, pack_id: str, context: ResolutionContext) -> frozenset[str] | None:
        """Return the only entities of a guest that exist for the call.

        None is every entity, for a pack that is no guest.
        """
        if not context._is_guest(pack_id):
            return None
        types = context._types_in(pack_id) or frozenset()
        shown = self._shown_ids.get((pack_id, types))
        if shown is None:
            store = self._stores[pack_id]
            shown = frozenset(
                record.entity_id
                for kind in types
                for record in store.list_entities_by_type(kind)
            )
            self._shown_ids[pack_id, types] = shown
        return shown

    def exists_for(self, hit: tuple[str, str], context: ResolutionContext) -> bool:
        """Whether the pack and entity of *hit* are among those that a call searches.

        The domains of the call are not checked.
        """
        pack_id, entity_id = hit
        shown = self._shown(pack_id, context)
        return shown is None or entity_id in shown

    def _with_retired_parents(self, context: ResolutionContext) -> ResolutionContext:
        """Return the context with the current ID of each parent and its retired ones.

        The user's own data can link to a parent by an ID that is now retired. The
        caller keeps the context as it was given, which is what results, review files
        and capabilities show.
        """
        retired = self._view.retired
        parents: dict[str, None] = {}
        for parent in context.parent_ids or ():
            current = retired.replacement_of(parent) or parent
            parents.update(dict.fromkeys((current, *retired.former_ids(current))))
        if parents.keys() == set(context.parent_ids or ()):
            return context
        return context.model_copy(update={"parent_ids": [*parents]})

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

    def ids_with_other_type(
        self, entity_ids: set[str], types: frozenset[str]
    ) -> set[str]:
        """Return the IDs that have one of *types* in another module of resolvekit's."""
        return self._view.ids_with_other_type(entity_ids, types)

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
        loaded packs) in loading order and returns the normalization from the
        first pack whose ``available_code_systems`` declares *system*.  Falls
        back to ``BaseNormalizer().normalize_code`` when no pack owns the system.

        This mirrors how ``pack_normalizers`` wires the text normalizer through
        the runner. The code normalizer is resolved for each domain, so that
        content transforms (e.g. DUNS dash-strip in ``OrgNormalizer``) apply
        to a query as they did at build time.

        Args:
            system: Code system name (e.g., ``"iso3"``, ``"duns"``).
            value: Raw query value.
            pack_filter: When set, restrict pack search to those pack IDs.

        Returns:
            Normalized code value ready for a single ``lookup_code`` call.
        """
        for pack_id, runner in self._runners.items():
            if pack_filter is not None and pack_id not in pack_filter:
                continue
            if system in runner.available_code_systems:
                normalizer = self._pack_code_normalizers.get(pack_id)
                if normalizer is not None:
                    return normalizer.normalize_code(system, value)
                # The pack owns the system but has no code normalizer, so the
                # default below applies.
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
                aggregates across every loaded pack.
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
        trace: TraceSink | None = None,
    ) -> tuple[list[tuple[str | None, str]], bool]:
        context = self._with_retired_parents(context)
        candidates = [
            (pack_id, runner)
            for pack_id, runner in sorted(self._runners.items())
            if (pack_filter is None or pack_id in pack_filter)
            and system in runner.available_code_systems
        ]
        # A stored short CIK stays authoritative across packs: the padded
        # fallback runs only when no pack holds the key as given.
        for pad in (False, True) if system == "sec:cik" else (True,):
            matches: dict[str, tuple[str | None, str]] = {}
            filtered = False
            for pack_id, runner in candidates:
                hits, pack_filtered = runner._exact_code_matches(
                    system,
                    value,
                    self._context_in(pack_id, context),
                    shown=self._shown(pack_id, context),
                    pack_filter=pack_filter,
                    deadline=deadline,
                    pad=pad,
                    trace=trace,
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
        _is_blocked: Callable[[str], bool] = lambda text: False,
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
            query,
            context,
            trace_sink=trace_sink,
            deadline=deadline,
            _is_blocked=_is_blocked,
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
        _budget: int = 0,
        _is_blocked: Callable[[str], bool] = lambda text: False,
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
            _budget=_budget,
            _is_blocked=_is_blocked,
        )

    def _run(
        self, query: Query, context: ResolutionContext, **options
    ) -> PipelineResult:
        """Temporary: also answer with the new matcher, and log both answers."""
        found = self._run_one(query, context, **options)
        path = os.environ.get("RESOLVEKIT_SHADOW")
        plain = (
            not any(
                options.get(o)
                for o in ("_ranked", "_allowed", "_names_in", "_as_typed")
            )
            and options.get("_allowed") is None
        )
        if path and plain and not isinstance(context, _SpanContext):
            import json

            os.environ["RESOLVEKIT_MATCHER"] = "new"
            try:
                new = self._run_one(query, context, **options).result
            except Exception as error:
                new = ResolutionResult._from_error(error)
            finally:
                os.environ["RESOLVEKIT_MATCHER"] = "old"
            old = found.result
            row = {
                "test": os.environ.get("PYTEST_CURRENT_TEST", ""),
                "text": query.raw_text,
                "domains": sorted(query.domains or ()),
                "packs": sorted(self._packs),
                "context": {k: str(v) for k, v in context.model_dump().items() if v},
                **{
                    name: [
                        r.status.value,
                        r.entity_id,
                        r.match_tier and r.match_tier.value,
                        [x.value for x in r.reasons],
                        [c.entity_id for c in r.candidates],
                        r.is_spelling_correction,
                    ]
                    for name, r in (("old", old), ("new", new))
                },
            }
            with open(f"{path}.{os.getpid()}", "a") as file:
                file.write(json.dumps(row) + "\n")
        return found

    def _run_one(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
        _ranked: bool = False,
        _allowed: frozenset[tuple[str | None, str]] | None = None,
        _names_in: frozenset[str] | None = None,
        _budget: int = 0,
        _as_typed: bool = False,
        _is_blocked: Callable[[str], bool] = lambda text: False,
    ) -> PipelineResult:
        """Internal implementation: run resolution and return a PipelineResult.

        *_allowed* limits the search to the listed entities, each with its pack or
        with None for any pack. *_budget* raises the number of candidates that a
        *_ranked* search takes from each source.
        *_names_in* looks the text up as a stored name in exactly these packs.
        *_as_typed* reads the text only as it is: no other form of the name is tried,
        and the text of a spelling correction is not resolved to check the match.
        *_is_blocked* says which texts name nothing.
        """
        trace = trace_sink if trace_sink is not None else self._trace
        tracing = trace_enabled(trace)
        try:
            context = self._with_retired_parents(context)
            if _names_in is None and not _as_typed:
                closed = self._without_end_stop(query, context, deadline=deadline)
                query = query if _is_blocked(closed.raw_text) else closed
            if _names_in is not None:
                target_packs, reason = sorted(_names_in), "Name from a capability"
            else:
                target_packs, reason = self._select_packs(
                    query, context, listed_only=_allowed is not None
                )

            if tracing:
                trace.emit(
                    TraceEvent(
                        event_type=EventType.DECIDED,
                        source="multi_runner",
                        data={"target_packs": list(target_packs), "reason": reason},
                    )
                )

            if os.environ.get("RESOLVEKIT_MATCHER") == "new":
                return self._match_names(
                    query,
                    context,
                    target_packs,
                    deadline,
                    trace,
                    allowed=_allowed,
                    names_only=_names_in is not None,
                    most=max(_budget, _MOST_RANKED) if _ranked else 0,
                )

            results: dict[str, ResolutionResult] = {}
            candidates_by_pack: dict[str, list[Candidate]] = {}
            failures: list[tuple[str, tuple[ReasonCode, ...]]] = []
            cause: Cause | None = None
            pack_normalizations: list[tuple[str, str]] = []

            for pack_id in target_packs:
                if deadline is not None and time.monotonic() >= deadline:
                    return PipelineResult(result=_TIMEOUT_RESULT, candidates=None)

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
                try:
                    shown = allowed = self._shown(pack_id, context)
                except ResolverClosedError:
                    raise
                except Exception as error:
                    emit_pipeline_error(trace, error)
                    found = ResolutionResult._from_error(error)
                    results[pack_id] = found.model_copy(update={"pack_id": pack_id})
                    failures.append((pack_id, found.reasons))
                    cause = cause or found._cause
                    continue
                if _allowed is not None:
                    ids = {
                        entity_id
                        for scope, entity_id in _allowed
                        if scope is None or scope == pack_id
                    }
                    if shown is not None:
                        ids &= shown
                    if not ids:
                        continue
                    store = self._stores[pack_id]
                    allowed = frozenset(store.entity_types_by_id(ids))
                    if not allowed:
                        continue
                pack_context = self._context_in(pack_id, context)
                if _ranked or allowed is not None or _names_in is not None:
                    run_result = runner.resolve_detailed(
                        pack_query,
                        pack_context,
                        trace_sink=trace,
                        deadline=deadline,
                        _ranked=_ranked,
                        _allowed=allowed,
                        _names_only=_names_in is not None,
                        _budget=_budget,
                    )
                else:
                    run_result = runner.resolve_detailed(
                        pack_query,
                        pack_context,
                        trace_sink=trace,
                        deadline=deadline,
                    )
                results[pack_id] = found = run_result.result
                if shown is not None:
                    # The code can belong to an entity that the call does not search.
                    found._code_out_of_scope = False
                failed = found.status is ResolutionStatus.ERROR
                # A pack without the requested types could not have held the answer.
                if (failed or found._pack_failures) and self._may_hold_types(
                    pack_id, context
                ):
                    failures += (
                        [(pack_id, found.reasons)] if failed else found._pack_failures
                    )
                    cause = cause or found._cause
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
                result._cause = cause
                return PipelineResult(result=result, candidates=candidates)

            answered = {r.entity_id for r in results.values() if r.is_resolved}
            stand_ins = [
                pack_id
                for pack_id, result in results.items()
                if result._named_after not in answered
                and self._stands_in(pack_id, results, query, context)
            ]
            for pack_id in stand_ins:
                del results[pack_id]
                if tracing:
                    trace.emit(
                        TraceEvent(
                            event_type=EventType.DECIDED,
                            source="multi_runner",
                            data={
                                "dropped_pack": pack_id,
                                "reason": "The context rules out the entity named",
                            },
                        )
                    )

            merged_result, winning_pack_id = self._merge_results(
                results, trace, context
            )

            if (
                _names_in is None
                and _allowed is None
                and not _as_typed
                and not failures
                and not _names_literally(merged_result)
            ):
                named = self._as_written_elsewhere(
                    query, context, deadline=deadline, is_blocked=_is_blocked
                )
                if named is None:
                    named = self._inside_named_area(
                        query,
                        context,
                        merged_result,
                        deadline=deadline,
                        is_blocked=_is_blocked,
                    )
                if named is not None:
                    return named
                ruled_out = self._ruled_out_by_date(
                    query,
                    context,
                    merged_result,
                    packs=frozenset(target_packs),
                    deadline=deadline,
                    is_blocked=_is_blocked,
                )
                if ruled_out is not None:
                    merged_result, winning_pack_id = ruled_out, None

            if (
                ReasonCode.NO_CANDIDATES in merged_result.reasons
                and merged_result.candidates
            ):
                # The candidates have too many other letters, or share only words.
                reason = (
                    ReasonCode.WEAK_SPELLING_CORRECTION
                    if merged_result.is_spelling_correction
                    else ReasonCode.PARTIAL_NAME
                )
                merged_result = merged_result.model_copy(update={"reasons": (reason,)})

            if failures:
                merged_result = merged_result.model_copy()
                merged_result._pack_failures = tuple(failures)
                merged_result._cause = merged_result._cause or cause

            winning_candidates = self._find_winning_candidates(
                merged_result, candidates_by_pack, winning_pack_id
            )
            details = PipelineResult(
                result=merged_result,
                candidates=winning_candidates,
                pack_id=winning_pack_id,
            )
            if _names_in is None and not _as_typed:
                details = self._no_surer_than_corrected(
                    query, context, details, trace, allowed=_allowed, deadline=deadline
                )
            details._set_pack_normalizations(tuple(pack_normalizations))
            return details

        except ResolverClosedError:
            raise
        except Exception as e:
            emit_pipeline_error(trace, e)
            return PipelineResult(
                result=ResolutionResult._from_error(e), candidates=None
            )

    @cached_property
    def _name_matching(self) -> NameMatching:
        return NameMatching(self._stores, self._runners)

    def _match_names(
        self,
        query: Query,
        context: ResolutionContext,
        packs: list[str],
        deadline: float | None,
        trace: TraceSink,
        *,
        allowed: frozenset[_Identity] | None,
        names_only: bool,
        most: int,
    ) -> PipelineResult:
        queries: dict[str, Query] = {}
        for pack_id in packs:
            with contextlib.suppress(NormalizationError):
                queries[pack_id] = self._query_for_pack(pack_id, query)
        text = (
            query.normalized.normalized
            if self._use_prepared_normalization
            else query.raw_text
        )
        # "the EU" has the code "EU".
        code = _with_text(query, _ARTICLE.sub("", query.raw_text))
        try:
            details, failed = self._name_matching.resolve(
                query,
                text,
                queries=queries,
                code_queries={p: self._query_for_pack(p, code) for p in queries},
                contexts={p: self._context_in(p, context) for p in queries},
                shown={p: self._searched(p, context, allowed) for p in queries},
                context=context,
                deadline=deadline,
                trace=trace,
                names_only=names_only,
                most=most,
            )
        except TimeoutError:
            return PipelineResult(result=_TIMEOUT_RESULT, candidates=None)
        errors = {
            pack_id: ResolutionResult._from_error(error)
            for pack_id, error in failed.items()
            if pack_id in queries and self._may_hold_types(pack_id, context)
        }
        if errors:
            result = details.result.model_copy()
            result._pack_failures = tuple((p, r.reasons) for p, r in errors.items())
            result._cause = next(iter(errors.values()))._cause
            details = PipelineResult(
                result=result, candidates=details.candidates, pack_id=details.pack_id
            )
        details._set_pack_normalizations(
            tuple((p, q.normalized.normalized) for p, q in queries.items())
        )
        return details

    def _searched(
        self,
        pack_id: str,
        context: ResolutionContext,
        allowed: frozenset[_Identity] | None,
    ) -> frozenset[str] | None:
        """Return the only entities of a pack that a call searches, or None for all."""
        shown = self._shown(pack_id, context)
        if allowed is None:
            return shown
        ids = frozenset(eid for pack, eid in allowed if pack in (None, pack_id))
        return ids if shown is None else ids & shown

    def _no_surer_than_corrected(
        self,
        query: Query,
        context: ResolutionContext,
        details: PipelineResult,
        trace: TraceSink,
        *,
        allowed: frozenset[tuple[str | None, str]] | None,
        deadline: float | None,
    ) -> PipelineResult:
        """Return *details*, or an ambiguous result if the corrected text gives one.

        A correction finds only the owners of the corrected name. Text search finds the
        longer names that hold it, and it reads the text as typed. So the corrected
        text is resolved too, and a match that it does not share is ambiguous. The result
        keeps the owners of the corrected text for a tie-break.

        A text made up by correcting each word need not be a name. The correction has
        then already searched the longer names for it.
        """
        result = details.result
        if not result.is_spelling_correction or not (
            result.is_resolved or ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY in result.reasons
        ):
            return details
        matched = result.entity_id or result.candidates[0].entity_id
        winner = next(
            (c for c in details.candidates or () if c.entity_id == matched), None
        )
        correction = spelling_correction(winner) if winner is not None else None
        if winner is None or correction is None:
            return details
        if isinstance(context, _SpanContext):
            context = context.model_copy(update={"detected_names": ()})
        for text in correction.texts:
            found = self._run(
                _with_text(query, text),
                context,
                trace_sink=NullTraceSink(),
                deadline=deadline,
                _allowed=allowed,
                _as_typed=True,
            )
            if found.result.status is ResolutionStatus.ERROR:
                return found
            if _names_literally(found.result) and found.result.entity_id != matched:
                if trace_enabled(trace):
                    trace.emit(
                        TraceEvent(
                            event_type=EventType.DECIDED,
                            source="multi_runner",
                            data={
                                "status": ResolutionStatus.AMBIGUOUS.value,
                                "reason": f"The corrected text {text!r} has other matches",
                            },
                        )
                    )
                return _as_ambiguous_correction(details, winner, found, correction)
        return details

    def stores_apart(
        self, text: str, plain: str, domains: frozenset[str] | None
    ) -> bool:
        """Whether a pack stores *text* as a name or code that differs from *plain*.

        The org pack ignores quotation marks, so there `"Hope"` and `Hope` are one name.
        """
        for pack_id in domains or self._stores:
            store = self._stores[pack_id]
            normalizer = self.pack_normalizers.get(pack_id, _DEFAULT_NORMALIZER)
            if store.lookup_code_any(text.strip().casefold()):
                return True
            try:
                key, plain_key = map(normalizer.normalize, (text, plain))
            except NormalizationError:
                continue
            if key != plain_key and store.lookup_name_exact(key):
                return True
        return False

    def _without_end_stop(
        self, query: Query, context: ResolutionContext, *, deadline: float | None
    ) -> Query:
        """Return *query* without punctuation at its end, if the rest is stored."""
        typed = query.raw_text
        closed = _with_text(query, without_end_stop(typed))
        if (
            closed.raw_text == typed
            or not self.stored_text(closed, context, deadline=deadline).owners
            or self.stores_apart(typed, closed.raw_text, query.domains)
        ):
            return query
        return closed

    def _as_written_elsewhere(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        deadline: float | None,
        is_blocked: Callable[[str], bool],
    ) -> PipelineResult | None:
        """Return the result of a stored name that *query* writes in another form.

        "Korea (Republic of)" is the stored "Republic of Korea", and "The World Bank"
        is "World Bank". The result is the one of the stored name, so it can be
        ambiguous. Returns None when no form is a stored name. "World Bank Group (WBG)"
        is a form of "World Bank Group", as :meth:`_with_short_name` says.

        "Kenya (1)" is "Kenya" with a footnote mark. A number in brackets can tell two
        of the caller's own records apart, so their names keep it.
        """
        packs = frozenset(
            pack
            for pack in self.packs_in_scope(query, context)
            if self._runners[pack]._finds_names
        )
        typed = query.raw_text
        forms = ((form, False) for form in other_forms(typed))
        if (name := without_note_marks(typed)) != typed:
            name = unwrapped(name)
            unmarked = chain([(name,)], other_forms(name))
            forms = chain(forms, ((form, True) for form in unmarked))
        find = partial(
            self._named_in_form,
            query,
            context=context,
            packs=packs,
            deadline=deadline,
            is_blocked=is_blocked,
        )
        for readings, had_marks in forms:
            if found := find(readings, had_marks=had_marks):
                return found
        name = without_country_label(typed)
        types = context.entity_types
        if name != typed and (not types or has_type(COUNTRY_TYPE, types)):
            countries = context.model_copy(
                update={"entity_types": frozenset({COUNTRY_TYPE})}
            )
            for readings in chain([(name,)], other_forms(name)):
                if found := find(readings, context=countries):
                    return found
        parts = name_and_short_name(typed)
        if parts is None:
            return None
        name, short = parts
        for readings in chain([(name,)], other_forms(name)):
            if found := find(readings):
                return self._with_short_name(
                    query, context, found, name=name, short=short, deadline=deadline
                )
        return None

    def _inside_named_area(
        self,
        query: Query,
        context: ResolutionContext,
        whole: ResolutionResult,
        *,
        deadline: float | None,
        is_blocked: Callable[[str], bool],
    ) -> PipelineResult | None:
        """Return the place of a text that also names the area around it.

        "Munich, Bavaria" is the "Munich" inside Bavaria. If Bavaria has no such place,
        the result is the closest name there or no match, so *whole*, the inexact match
        of the whole text, does not count. Returns None when *whole* is in another
        domain, as for "Green Party, Kenya", when it is a name with these words or a
        record of the caller's, and when the text names no area.
        """
        areas_named = cache(
            partial(self._areas_named, query, deadline=deadline, is_blocked=is_blocked)
        )
        readings = [
            (name, areas, [areas_named(area) for area in areas])
            for name, areas in places_and_areas(query.raw_text)
            if all(areas_named(area) for area in areas)
        ]
        # "Saudi Arabia" has the words of "Arabia, Saudi".
        if not readings or self._is_any_of(
            whole, partial(self._has_the_words_of, query)
        ):
            return None
        for name, areas, owners in readings:
            # "Berlin, Berlin" and "Seoul, Seoul Special City". "Congo, DR Congo" names
            # two countries.
            own = [
                area.casefold() == name.casefold()
                or not areas_named(area, kinds=frozenset({COUNTRY_TYPE}))
                for area in areas
            ]
            if found := self._stored_inside(
                query,
                context,
                name,
                owners,
                own=own,
                deadline=deadline,
                is_blocked=is_blocked,
            ):
                return found
        name, _, owners = readings[-1]
        packs = _packs_of(owners)
        is_in_other_domain = (
            whole.status is not ResolutionStatus.NO_MATCH and whole.pack_id not in packs
        )
        if (
            is_in_other_domain
            # A record of the caller's may have no link to the area.
            or self._is_any_of(whole, self._is_own_record)
            # "China, Hong Kong SAR" and "Denmark, Greenland, Faeroe Islands" have
            # another order.
            or areas_named(name, kinds=frozenset({COUNTRY_TYPE}))
            or not all(
                self._are_inside(query, inner, outer, deadline=deadline)
                for inner, outer in pairwise(owners)
            )
        ):
            return None
        found = self._closest_inside(
            query,
            context,
            name,
            owners[0],
            packs=packs,
            deadline=deadline,
            is_blocked=is_blocked,
        )
        # *whole* lists the closest names.
        is_empty = (
            found.result.status is ResolutionStatus.NO_MATCH
            and whole.status is ResolutionStatus.NO_MATCH
        )
        return None if is_empty else found

    def _closest_inside(
        self,
        query: Query,
        context: ResolutionContext,
        name: str,
        area: tuple[Owner, ...],
        *,
        packs: frozenset[str],
        deadline: float | None,
        is_blocked: Callable[[str], bool],
    ) -> PipelineResult:
        """Return the closest match for *name* inside *area*, or no match."""
        place = _with_text(query, name).model_copy(update={"domains": packs})
        found = self._run(
            place,
            _inside(context, area),
            trace_sink=NullTraceSink(),
            deadline=deadline,
            _is_blocked=is_blocked,
        )
        result = found.result
        if result.status is ResolutionStatus.ERROR:
            return found
        is_match = result.is_resolved or (
            result.status is ResolutionStatus.AMBIGUOUS and bool(result.candidates)
        )
        if context.parent_ids and result.is_resolved:
            hit = (result.pack_id or "", result.entity_id or "")
            is_match = bool(
                self.retain_in_scope(place, context, [hit], deadline=deadline)
            )
        if is_match or (
            result.status is ResolutionStatus.NO_MATCH and result.candidates
        ):
            return found
        return PipelineResult(
            result=ResolutionResult(
                status=ResolutionStatus.NO_MATCH, reasons=(ReasonCode.NO_CANDIDATES,)
            ),
            candidates=None,
        )

    def _has_the_words_of(self, query: Query, pack_id: str, entity_id: str) -> bool:
        record = self._stores[pack_id].get_entity(entity_id)
        return record is not None and any(
            has_same_words(query.raw_text, name.value) for name in record.names
        )

    def _is_any_of(
        self, result: ResolutionResult, test: Callable[[str, str], bool]
    ) -> bool:
        """Whether *test* holds for the match, or for one that is as likely."""
        if result.entity_id and result.pack_id:
            return test(result.pack_id, result.entity_id)
        return result.status is ResolutionStatus.AMBIGUOUS and any(
            test(pack_id, candidate.entity_id)
            for candidate in result.candidates
            for pack_id in self._stores
        )

    def _stored_inside(
        self,
        query: Query,
        context: ResolutionContext,
        name: str,
        areas: list[tuple[Owner, ...]],
        *,
        own: list[bool],
        deadline: float | None,
        is_blocked: Callable[[str], bool],
    ) -> PipelineResult | None:
        """Return the result for the places with exactly *name* inside all *areas*.

        Each of *areas* holds the records that share its name, and one is enough. *own*
        says which of them can also be the place. Such an area counts as inside itself
        when no other place is. Returns None when there is no such place.
        """
        scopes = [_inside(context, named) for named in areas]
        if context.parent_ids:
            scopes.append(context)
        for form in chain([name], chain.from_iterable(other_forms(name))):
            check_deadline(deadline)
            if is_blocked(form):
                continue
            place = _with_text(query, form)
            place = place.model_copy(update={"domains": _packs_of(areas)})
            found = [
                _ids_of(self.stored_text(place, scope, deadline=deadline).owners)
                for scope in scopes
            ]
            inside = frozenset.intersection(*found)
            if not inside and any(own):
                named = self.stored_text(place, context, deadline=deadline).owners
                for at in compress(count(), own):
                    found[at] |= _ids_of(named) & _ids_of(areas[at])
                inside = frozenset.intersection(*found)
            if inside:
                return self._run(
                    place,
                    context,
                    trace_sink=NullTraceSink(),
                    deadline=deadline,
                    _allowed=inside,
                    _as_typed=True,
                )
        return None

    def _areas_named(
        self,
        query: Query,
        text: str,
        *,
        kinds: frozenset[str] = AREA_TYPES,
        deadline: float | None,
        is_blocked: Callable[[str], bool],
    ) -> tuple[Owner, ...]:
        """Return the areas of these types with the name or code *text*."""
        areas = ResolutionContext(entity_types=kinds)
        for form in chain([text], chain.from_iterable(other_forms(text))):
            check_deadline(deadline)
            if is_blocked(form):
                continue
            named = _with_text(query, form)
            if owners := self.stored_text(named, areas, deadline=deadline).owners:
                return owners
        return ()

    def _are_inside(
        self,
        query: Query,
        inner: tuple[Owner, ...],
        outer: tuple[Owner, ...],
        *,
        deadline: float | None,
    ) -> bool:
        """Whether one of *inner* lies inside one of *outer*."""
        hits = [(owner.pack_id, owner.entity_id) for owner in inner]
        scope = _inside(ResolutionContext(), outer)
        return bool(self.retain_in_scope(query, scope, hits, deadline=deadline))

    def _named_in_form(
        self,
        query: Query,
        readings: tuple[str, ...],
        *,
        context: ResolutionContext,
        packs: frozenset[str],
        deadline: float | None,
        is_blocked: Callable[[str], bool],
        had_marks: bool = False,
    ) -> PipelineResult | None:
        """Return the result of *readings*, if one of them is a stored name.

        With *had_marks*, a name of the caller's own records does not count.
        """
        named = []
        for form in readings:
            if is_blocked(form):
                continue
            other = _with_text(query, form)
            if had_marks and any(
                self._is_own_text(pack, other, records_only=True) for pack in packs
            ):
                continue
            # Most forms are no name, which a lookup shows without a search.
            owned = found = self._run(
                other,
                context,
                trace_sink=NullTraceSink(),
                deadline=deadline,
                _names_in=packs,
            )
            if found.result.is_resolved or found.result.is_ambiguous:
                found = self._run(
                    other,
                    context,
                    trace_sink=NullTraceSink(),
                    deadline=deadline,
                    _as_typed=True,
                )
            if found.result.status is ResolutionStatus.ERROR:
                return found
            if (
                found.result.is_resolved
                and _is_literal(found.result)
                and not _is_candidate(found, owned)
            ):
                # "the AU" can be the name "AU" or the code of Australia.
                named.append(owned)
            if _names_literally(found.result):
                named.append(found)
        return _one_or_ambiguous(named) if named else None

    def _ruled_out_by_date(
        self,
        query: Query,
        context: ResolutionContext,
        result: ResolutionResult,
        *,
        packs: frozenset[str],
        deadline: float | None,
        is_blocked: Callable[[str], bool],
    ) -> ResolutionResult | None:
        """Return no match if *query* names only records of *packs* out of date.

        The inexact matches in *result* are other records, so none of them can be the
        answer. The text can be written in another form, as in
        :meth:`_as_written_elsewhere`. Returns None without a date, or when no such
        record has it as a name or code.
        """
        as_of = context.as_of
        if as_of is None:
            return None
        undated = context.model_copy(update={"as_of": None})

        def owners_of(text: str) -> list[Owner]:
            query_of_text = _with_text(query, text)
            found = self.stored_text(query_of_text, undated, deadline=deadline)
            return [owner for owner in found.owners if owner.pack_id in packs]

        def named(name: str) -> list[Owner]:
            for readings in chain([(name,)], other_forms(name)):
                owners = {
                    (owner.pack_id, owner.entity_id): owner
                    for form in readings
                    if not is_blocked(form)
                    for owner in owners_of(form)
                }
                if owners:
                    return [*owners.values()]
            return []

        owners = named(query.raw_text)
        label = without_country_label(query.raw_text)
        if not owners and label != query.raw_text:
            undated = undated.model_copy(
                update={"entity_types": frozenset({COUNTRY_TYPE})}
            )
            owners = named(label)
        elif not owners and (parts := name_and_short_name(query.raw_text)):
            name, short = parts
            owners = named(name)
            short_for = {(owner.pack_id, owner.entity_id) for owner in owners_of(short)}
            both = [one for one in owners if (one.pack_id, one.entity_id) in short_for]
            if both or not are_initials(short, name):
                owners = both
        return ruled_out_by_date(
            result,
            owners,
            as_of,
            lambda pack_id, eid: self._stores[pack_id or ""].get_entity(eid),
        )

    def _with_short_name(
        self,
        query: Query,
        context: ResolutionContext,
        found: PipelineResult,
        *,
        name: str,
        short: str,
        deadline: float | None,
    ) -> PipelineResult | None:
        """Return the result *found* for *name*, if *short* is short for it.

        *short* is a name or code of an entity found, or the initials of *name*. "World
        Bank (Kenya)" is neither, so it is not the World Bank. Of several entities with
        the name, the only one that has the short name is meant.
        """
        result = found.result
        if result.status is ResolutionStatus.ERROR:
            return found
        named = {
            candidate.entity_id
            for candidate in result.candidates
            if result.entity_id in (None, candidate.entity_id)
            and _is_literal(candidate)
        }
        owners = self.stored_text(
            _with_text(query, short), context, deadline=deadline
        ).owners
        both = named.intersection(owner.entity_id for owner in owners)
        if ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY in result.reasons:
            # The short name can be the agency's own, as in "Department of Agriculture
            # (USDA)", although other countries have the long one.
            own = self._run(
                _with_text(query, short),
                context,
                trace_sink=NullTraceSink(),
                deadline=deadline,
                _as_typed=True,
            )
            is_own = own.result.is_resolved and own.result.entity_id in named
            return own if is_own else found
        if result.is_ambiguous and len(both) == 1:
            return self._run(
                _with_text(query, name),
                context,
                trace_sink=NullTraceSink(),
                deadline=deadline,
                _allowed=frozenset((None, entity_id) for entity_id in both),
                _as_typed=True,
            )
        return found if both or are_initials(short, name) else None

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

    def _select_packs(
        self, query: Query, context: ResolutionContext, *, listed_only: bool
    ) -> tuple[list[str], str]:
        """Return the packs to search, and why, for the trace.

        Without a requested domain or type, a short word such as "in" or "Aus" is
        not looked up in a pack whose abbreviations are written in capitals,
        unless the caller's own data has it as a name or code there. *listed_only* turns
        that off for a search among listed entities.

        Raises:
            ValueError: If ``query.domains`` names a pack that is not loaded.
        """
        if isinstance(context, _SpanContext):
            return sorted(context.detected_packs), "Detected mention"
        if query.domains:
            if unknown := sorted(query.domains - self._runners.keys()):
                raise ValueError(
                    f"Unknown domains: {unknown}. "
                    f"Available packs: {sorted(self._runners)}"
                )
            return sorted(query.domains), "Requested domains"
        if context.entity_types:
            return sorted(
                p for p in self._runners if self._may_hold_types(p, context)
            ), "Requested types"
        packs = sorted(self._runners)
        if len(packs) > 1 and not listed_only and is_short_word(query.raw_text):
            reading = [p for p in packs if self._reads_short_word(p, query)]
            if len(reading) < len(packs):
                return reading, "Short word outside capitals"
        return packs, "All domains"

    def _reads_short_word(self, pack_id: str, query: Query) -> bool:
        """Whether a short word outside capitals can mean an entity of the pack."""
        hints = self._packs[pack_id].routing_hints
        if hints is None or not hints.abbreviations_in_capitals:
            return True
        return self._is_own_text(pack_id, query)

    def _is_own_text(
        self, pack_id: str, query: Query, *, records_only: bool = False
    ) -> bool:
        """Whether the caller's own data has the text as a name or code in the pack.

        With *records_only*, a name or code that the caller added to a bundled record
        does not count.
        """
        try:
            owners = self._own_owners(pack_id, query)
            return any(
                not records_only or self._is_own_record(pack_id, entity_id)
                for entity_id in owners
            )
        except NormalizationError:
            return False
        except ResolverClosedError:
            raise
        except Exception:
            return True  # The pack's own pipeline reports the failing store.

    def _own_owners(self, pack_id: str, query: Query) -> Iterator[str]:
        """Yield the entities that have the text as a name or code in the caller's data."""
        runner, store = self._runners[pack_id], self._stores[pack_id]
        for key in name_keys(self._query_for_pack(pack_id, query)):
            yield from store.lookup_user_name_exact(key)
        for system in runner.available_code_systems:
            yield from lookup_exact_code(
                system,
                query.raw_text,
                normalize=runner._code_normalizer.normalize_code,
                lookup=store.lookup_user_code,
            )[1]

    def _is_foreign(
        self, pack_id: str, entity_id: str, context: ResolutionContext
    ) -> bool:
        """Whether the entity is a body of another country than *context* names."""
        entity = self._stores[pack_id].get_entity(entity_id)
        policy = self._runners[pack_id]._decision_policy
        return entity is not None and policy._is_foreign(entity, context)

    def _is_own_record(self, pack_id: str, entity_id: str) -> bool:
        """Whether the caller's data holds the displayed name of the entity."""
        store = self._stores[pack_id]
        record = store.get_entity(entity_id)
        return record is not None and entity_id in store.lookup_user_name_exact(
            record.canonical_name_norm, {"canonical"}
        )

    def _stands_in(
        self,
        pack_id: str,
        results: dict[str, ResolutionResult],
        query: Query,
        context: ResolutionContext,
    ) -> bool:
        """Whether a match only replaces an entity that the context ruled out.

        With the country FR, "Russia" is neither the agency reported as "Russia"
        nor "Greenland" the company Greenland Holdings, because another searched
        pack owns the name. "International Monetary Fund (IMF)" is still the
        organization, because the text has its whole name. ``parent_ids`` asks for
        what belongs to the country, agencies included.
        """
        result = results[pack_id]
        namesake = result._named_after
        if namesake is not None and namesake in (context.parent_ids or ()):
            return False
        partial = self._is_partial(pack_id, result, query)
        if namesake is None and not partial:
            return False
        for other, found in results.items():
            try:
                key = self._query_for_pack(other, query).normalized.normalized
                owners = [
                    entity_id
                    for entity_id in self._stores[other].lookup_name_exact(key)
                    if self.exists_for((other, entity_id), context)
                ]
            except Exception:
                continue  # The pack's own pipeline reported the failing store.
            ruled_out = (
                found.status is ResolutionStatus.NO_MATCH
                and ReasonCode.FILTERED_BY_CONSTRAINT in found.reasons
            )
            if namesake in owners or (partial and ruled_out and owners):
                return True
        return False

    def _is_partial(self, pack_id: str, result: ResolutionResult, query: Query) -> bool:
        """Whether each match has only names with words that the text lacks."""
        if result.is_resolved:
            matches = [c for c in result.candidates if c.entity_id == result.entity_id]
        elif result.is_ambiguous:
            matches = list(result.candidates)
        else:
            return False
        if _is_literal(result) or any(map(_is_literal, matches)):
            return False
        words = _words(self._query_for_pack(pack_id, query).normalized.normalized)
        entities = self._stores[pack_id].bulk_get_entities(
            [match.entity_id for match in matches]
        )
        # A name equal to the text would be an exact match, so the text has more words.
        return not any(
            _words(name.value_norm) < words
            for entity in entities.values()
            for name in entity.names
        )

    # Lookups for custom capabilities

    def packs_in_scope(
        self, query: Query, context: ResolutionContext
    ) -> frozenset[str]:
        """Return the packs whose entities the row may match.

        Only ``domain=`` and a detected mention restrict them.
        """
        available = frozenset(self._runners)
        if isinstance(context, _SpanContext):
            return available & context.detected_packs
        return available & query.domains if query.domains else available

    def stored_text(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        deadline: float | None = None,
    ) -> StoredText:
        """Return the owners that the selected exact matching finds for a row."""
        context = self._with_retired_parents(context)
        found = []
        for pack_id in sorted(self.packs_in_scope(query, context)):
            try:
                pack_query = self._query_for_pack(pack_id, query)
            except NormalizationError:
                continue
            found.append(
                self._runners[pack_id]._stored_text(
                    pack_query,
                    self._context_in(pack_id, context),
                    shown=self._shown(pack_id, context),
                    deadline=deadline,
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

        A retired ID that no loaded pack holds stands for its replacement.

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
        if not found and (new_id := self._view.retired.replacement_of(entity_id)):
            return self.find_id(new_id, packs, deadline=deadline)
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
            Exception: What a pack failed with, or a RuntimeError if that is unknown.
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
            failure = result._cause.error if result._cause is not None else None
            if failure is None or isinstance(failure, TimeoutError):
                # A TimeoutError from here would mean that *deadline* passed.
                raise RuntimeError(
                    "A domain failed to look up a name from a capability"
                ) from failure
            raise failure
        result = break_tie(result)
        if result.is_resolved and result.pack_id and result.entity_id:
            return [*found, (result.pack_id, result.entity_id)]
        return found + [
            (summary.pack_id or result.pack_id or "", summary.entity_id)
            for summary in (*result.candidates, *result._unlisted_exact)
            if is_exact(summary)
        ]

    def retain_in_scope(
        self,
        query: Query,
        context: ResolutionContext,
        found: Iterable[tuple[str, str]],
        *,
        deadline: float | None = None,
        trace: TraceSink | None = None,
    ) -> list[tuple[str, str]]:
        """Keep the entities that pass the row's hard filters, one pack for each.

        *trace* receives what each filter removed.

        Raises:
            TimeoutError: If a filter has to start after *deadline*.
        """
        context = self._with_retired_parents(context)
        by_pack: dict[str, list[str]] = {}
        for hit in found:
            if self.exists_for(hit, context):
                by_pack.setdefault(hit[0], []).append(hit[1])
        kept: dict[str, str] = {}
        for pack_id, entity_ids in by_pack.items():
            try:
                pack_query = self._query_for_pack(pack_id, query)
            except NormalizationError:
                pack_query = query
            for entity_id in self._runners[pack_id]._retain(
                pack_query,
                self._context_in(pack_id, context),
                entity_ids,
                deadline=deadline,
                trace=trace,
            ):
                kept.setdefault(entity_id, pack_id)
        return [(pack_id, entity_id) for entity_id, pack_id in kept.items()]

    def admitted(
        self, query: Query, context: ResolutionContext, packs: Iterable[str]
    ) -> frozenset[str]:
        """Return every ID of these packs that ``retain_in_scope`` keeps."""
        context = self._with_retired_parents(context)
        found: frozenset[str] = frozenset()
        for pack_id in sorted(packs):
            try:
                pack_query = self._query_for_pack(pack_id, query)
            except NormalizationError:
                pack_query = query
            admitted = self._runners[pack_id]._admitted(
                pack_query, self._context_in(pack_id, context)
            )
            if (shown := self._shown(pack_id, context)) is not None:
                admitted &= shown
            found = found | admitted if found else admitted
        return found

    def admits_all(self, context: ResolutionContext, packs: Iterable[str]) -> bool:
        """Whether no filter can exclude an entity of these packs in *context*."""
        context = self._with_retired_parents(context)
        return all(
            not context._is_guest(pack_id)
            and self._runners[pack_id]._admits_all(self._context_in(pack_id, context))
            for pack_id in packs
        )

    # Autocomplete, which bypasses the resolution pipeline

    def suggest_prefix(
        self,
        *,
        query_norm: str,
        top_k: int,
        entity_type_prefixes: frozenset[str] | None = None,
        fuzzy: Literal["auto", "always", "never"] = "auto",
        deadline: float | None = None,
        pack_filter: frozenset[str] | None = None,
        _every: bool = False,
    ) -> list[SuggestCandidate]:
        """Return a ranked list of suggest candidates across all loaded packs.

        Collects each pack's literal matches, re-normalizing the query per pack
        (mirroring the resolve loop), then merges the results: deduplicates by
        entity_id (first-store-in-load-order wins attribution), sorts by
        ``suggest_rank.sort_key``, and truncates to ``top_k``. Fuzzy matches rank
        below every literal one, so packs are only asked for them when the
        literal matches of all packs hold fewer than ``top_k`` entities.

        When several packs are searched, each is asked for ``top_k * 3`` candidates
        so the merge has enough headroom to surface globally-top entries that might
        be ranked lower in their own pack.

        MUST NOT reuse ``_merge_results``, ``_normalize_score``, or
        ``_build_ambiguous_result``. The cascade comparator is pack-agnostic.

        Args:
            query_norm: Already-normalized prefix (callers may supply the
                global-normalizer form; this method re-normalizes per pack).
            top_k: Maximum number of candidates to return.
            entity_type_prefixes: Optional entity type filter.
            fuzzy: Fuzzy policy propagated to each pack.
            deadline: Absolute ``time.monotonic()`` deadline. It is checked before
                each pack and passed to its search. A passed deadline gives
                partial results.
            pack_filter: When set, only query packs whose ID is in this set
                (mirrors ``domain=`` in the resolve loop).
            _every: Return every candidate that was read, also after ``top_k``.

        Returns:
            Sorted ``list[SuggestCandidate]``, at most ``top_k`` entries unless
            *_every* is set.
        """
        from resolvekit._core.engine.suggest_rank import sort_key

        pack_filter, scopes = scope_packs(
            pack_filter, entity_type_prefixes or (), self._hints
        )
        types = dict.fromkeys(self._runners, entity_type_prefixes)
        if scopes is not None:
            types.update(scopes.types)
        searched = {
            pack_id: runner
            for pack_id, runner in self._runners.items()
            if pack_filter is None or pack_id in pack_filter
        }
        pool_per_pack = top_k if len(searched) == 1 else top_k * 3

        # Literal matches of all in-scope packs (load order preserved).
        packs: list[tuple[str, str, dict[str, SuggestCandidate]]] = []

        for pack_id, runner in searched.items():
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
                except Exception as error:
                    record_retrieval_failure(error=error)

            literals = runner._suggest_literals(
                query_norm=pack_query_norm,
                top_k=pool_per_pack,
                entity_type_prefixes=types[pack_id],
                deadline=deadline,
            )
            packs.append((pack_id, pack_query_norm, literals))

        all_candidates: list[SuggestCandidate] = []
        literal_ids = {entity_id for _, _, found in packs for entity_id in found}
        if fuzzy == "never" or len(literal_ids) >= top_k:
            for _, _, literals in packs:
                all_candidates.extend(literals.values())
        else:
            for pack_id, pack_query_norm, literals in packs:
                all_candidates.extend(
                    self._runners[pack_id]._suggest_fuzzy(
                        literals,
                        query_norm=pack_query_norm,
                        top_k=pool_per_pack,
                        entity_type_prefixes=types[pack_id],
                        fuzzy=fuzzy,
                        deadline=deadline,
                    )
                )

        all_candidates.sort(key=sort_key)
        unique: dict[str, SuggestCandidate] = {}
        for candidate in all_candidates:
            unique.setdefault(candidate.entity_id, candidate)
            if len(unique) >= top_k and not _every:
                break
        return list(unique.values())

    def suggest_code(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        deadline: float | None = None,
    ) -> list[SuggestCandidate]:
        """Return the entities whose code is the text, as ``resolve()`` reads it.

        A code is no name, so :meth:`suggest_prefix` does not find it.
        """
        from resolvekit._core.engine.suggest_rank import sort_key

        try:
            stored = self.stored_text(query, context, deadline=deadline)
        except TimeoutError:
            record_retrieval_failure(ReasonCode.TIMEOUT)
            return []
        found = [
            self._runners[owner.pack_id]._suggested_code(owner, query.raw_text.strip())
            for owner in stored.owners
            if owner.tier is MatchTier.EXACT_CODE
        ]
        return sorted(
            (
                candidate
                for candidate in found
                if candidate is not None
                and has_type(candidate.entity_type, entity_type_prefixes)
            ),
            key=sort_key,
        )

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
                # Without a winning pack, only an unambiguous ID may supply evidence.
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

        if len(results) == 1:
            pack_id = next(iter(results))
            return results[pack_id], pack_id

        merged, winner = self._merge_multiple_results(results)
        if (
            merged.status is ResolutionStatus.NO_MATCH
            and merged.candidates
            and winner is not None
        ):
            return self._with_near_misses(merged, winner, results, context)
        return merged, winner

    def _may_hold_types(self, pack_id: str, context: ResolutionContext) -> bool:
        """Whether a pack can hold the requested entity types.

        A type that no pack declares could be in any pack. A pack that declares no
        types, or that it holds others, could hold any type.
        """
        if context._scopes is not None and pack_id in context._scopes.types:
            return True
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
    ) -> tuple[ResolutionResult, str | None]:
        """Merge results when multiple packs ran and none failed.

        A pack that rejected its best match still competes, so its rejection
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
        merged, winner = self._settle(contenders, yielding)
        places = [item for item in yielding if item[1]._place_in_capitals]
        if places:
            others = [item for item in yielding if item not in places]
            merged = merged.model_copy()
            merged._before_yield, _ = self._settle(contenders, others)
        return merged, winner

    def _with_near_misses(
        self,
        merged: ResolutionResult,
        winner: str,
        results: dict[str, ResolutionResult],
        context: ResolutionContext,
    ) -> tuple[ResolutionResult, str]:
        """List the candidates of a domain that the call names, then those of guests."""
        guests = [pack_id for pack_id in results if context._is_guest(pack_id)]
        named = [
            item
            for item in results.items()
            if item[0] not in guests and item[1].candidates
        ]
        if winner in guests and named:
            winner, merged = min(named, key=self._near_miss_sort_key)
        others = [
            summary
            for pack_id in guests
            if pack_id != winner
            for summary in self._with_pack(pack_id, results[pack_id].candidates)
        ]
        if others:
            candidates = (*merged.candidates, *others)[:MAX_RESULT_CANDIDATES]
            merged = merged.model_copy(update={"candidates": candidates})
        return merged, winner

    def _settle(
        self,
        contenders: list[tuple[str, ResolutionResult]],
        yielding: list[tuple[str, ResolutionResult]],
    ) -> tuple[ResolutionResult, str | None]:
        """Merge the contenders that do not yield, and keep the others in view."""
        merged, winner = self._merge_contenders(
            [item for item in contenders if item not in yielding]
        )
        # Entities that own the name but lost to a resolved match stay visible.
        beaten = contenders if merged.is_resolved else yielding
        namesakes = [
            summary
            for pack_id, result in beaten
            if pack_id != winner
            for summary in self._with_pack(pack_id, result.candidates)
            if is_exact(summary)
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

        "Russia" names the country before the agency reported as "Russia", and
        "Hessen" the region before the agency reported as "Hessen". When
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
        if result._named_after is None:
            return False
        if other_id != result._named_after and not (
            other._is_governed and is_exact(other) and not other._place_in_capitals
        ):
            return False
        named = [
            s for s in result.candidates if is_exact(s) or s.is_spelling_correction
        ]
        if any(self._has_user_alias_hit(pack_id, s) for s in named):
            return False  # The caller gave the agency this name on purpose.
        if is_exact(other):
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
            is_exact(match) and self._has_user_alias_hit(pack_id, match)
            for match in matches
        )

    def _merge_contenders(
        self,
        contenders: list[tuple[str, ResolutionResult]],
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
            return self._build_ambiguous_result(ranked), None

        # A user's exact alias can be a homonym of a code in another domain.
        # Do not let the score calibration silently choose between the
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
                    [(code_pack, code), *conflicts]
                ), None

        leading = ranked[0]
        pack_id, result = leading
        tier, neg_score, _ = self._result_sort_key(leading)
        competing = [leading]
        for item in ranked[1:]:
            _, other = item
            other_tier, other_neg_score, _ = self._result_sort_key(item)
            # Negative when the other pack is the more confident one.
            gap = other_neg_score - neg_score
            both_exact = is_exact(result) and is_exact(other)
            if not result.is_ambiguous and (
                other.is_ambiguous or other._part_of_several
            ):
                # Only an ambiguity at least as strong can unsettle a match.
                competes = gap <= 0 and (both_exact or other_tier <= tier)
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
        return self._build_ambiguous_result(competing), None

    def _has_user_alias_hit(self, pack_id: str, candidate: CandidateSummary) -> bool:
        """Return whether *candidate* matched on an alias that is user data."""
        return has_user_alias_hit(candidate, self._stores[pack_id])

    def _normalize_score(self, pack_id: str, raw_score: float) -> float:
        """Normalize pack-specific score to a comparable scale using declared bands."""
        band = self._score_bands.get(pack_id)
        if band is None:
            return raw_score  # No band declared

        # Piecewise linear normalization: map pack-specific bands to standard ranges.
        # Each tuple is (floor_threshold, target_start, target_size, ceiling).
        segments = [
            (band.high_floor, 0.85, 0.15, 1.0),
            (band.medium_floor, 0.6, 0.25, band.high_floor),
            (band.low_floor, 0.3, 0.3, band.medium_floor),
        ]

        for floor, target_start, target_size, ceiling in segments:
            if raw_score >= floor:
                range_size = ceiling - floor
                t = (raw_score - floor) / range_size if range_size > 0 else 0
                return target_start + t * target_size

        # Below low floor
        if band.low_floor > 0:
            return raw_score * (0.3 / band.low_floor)
        return 0.0

    def _result_sort_key(
        self, item: tuple[str, ResolutionResult]
    ) -> tuple[float, float, str]:
        """Order strongest tiers and normalized score first, with stable pack ties."""
        pack_id, result = item
        score = result.score
        if score is None and result.is_ambiguous:
            score = max(
                (
                    candidate.score or 0.0
                    for candidate in result.candidates
                    if candidate.match_tier == result.match_tier
                ),
                default=0.0,
            )
        return (
            -match_strength(result.match_tier, corrected=result.is_spelling_correction),
            -self._normalize_score(pack_id, score or 0.0),
            pack_id,
        )

    def _near_miss_sort_key(
        self, item: tuple[str, ResolutionResult]
    ) -> tuple[float, bool, bool, float, str]:
        """Order the unmatched result with the most confident candidate first.

        Without a score, a specific reason comes before the candidates, which
        are only spelling suggestions.
        """
        pack_id, result = item
        strength, neg_score, _ = self._result_sort_key(item)
        generic = result.score is None and ReasonCode.NO_CANDIDATES in result.reasons
        return (neg_score, generic, not result.candidates, strength, pack_id)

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
            -self._normalize_score(pack_id, candidate.scores.calibrated_score),
            pack_id,
        )

    def _build_ambiguous_result(
        self,
        resolved_results: list[tuple[str, ResolutionResult]],
    ) -> ResolutionResult:
        """Build ambiguous result by interleaving candidates from multiple packs.

        Packs take turns in order of match strength. Exact matches come first,
        so weaker hits cannot push out an entity that owns the name. A pack that
        rejected its best match comes last. Up to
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

        interleaved = list(
            islice(
                self._interleave_candidates(sorted_results),
                MAX_AMBIGUOUS_CANDIDATES,
            )
        )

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
        )
        merged._rejected_ids = frozenset().union(
            *(result._rejected_ids for _, result in sorted_results)
        )
        merged._disputed_ids = frozenset().union(
            *(result._disputed_ids for _, result in sorted_results)
        )
        listed = {(item.pack_id, item.entity_id) for item in interleaved}
        merged._unlisted_exact = tuple(
            summary
            for pack_id, result in sorted_results
            for summary in self._with_pack(
                pack_id, (*result.candidates, *result._unlisted_exact)
            )
            if is_exact(summary) and (summary.pack_id, summary.entity_id) not in listed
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
                (item.pack_id, item.entity_id, item.score) for item in interleaved
            }
            merged._calibrated_scores = tuple(
                score
                for _, result in sorted_results
                for score in result._calibrated_scores
                if score in visible
            )
        return merged

    def _interleave_candidates(
        self, sorted_results: list[tuple[str, ResolutionResult]]
    ) -> Iterator[CandidateSummary]:
        """Yield every exact match round-robin by pack, then the best others."""
        exact = []
        others = []
        for pack_id, result in sorted_results:
            summaries = self._with_pack(pack_id, result.candidates)
            exact.append([s for s in summaries if is_exact(s)])
            others.append(
                [s for s in summaries[:MAX_CANDIDATES_PER_PACK] if not is_exact(s)]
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

    # ResolverBackend introspection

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

    def context_keys(self, domains: frozenset[str] | None = None) -> frozenset[str]:
        """Return the fields of a context that *domains*, or any domain, can apply."""
        return frozenset().union(
            *(
                runner.context_keys()
                for pack_id, runner in self._runners.items()
                if not domains or pack_id in domains
            )
        )

    @cached_property
    def name_languages(self) -> frozenset[str] | None:
        """Return the languages of the names in the loaded stores, or None if unknown."""
        return union_unless_unknown(
            runner.name_languages for runner in self._runners.values()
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
            entity_type: Entity type string to filter by (e.g. "org.institution").
        """
        return self._view.list_entities_by_type(entity_type=entity_type)

    def lookup_pack_id(self) -> str | None:
        """Return None, since a multi-pack runner has no single pack ID."""
        return None

    def store_for_domain(self, domain: str) -> EntityStore:
        """Return the EntityStore for *domain*.

        Args:
            domain: Exact domain pack ID (e.g. ``"geo"`` or ``"org"``).

        Raises:
            ValueError: If *domain* is empty or no store is found for it.
        """
        if not domain:
            raise ValueError("store_for_domain requires a non-empty domain pack ID")
        if domain in self._stores:
            return self._stores[domain]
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
