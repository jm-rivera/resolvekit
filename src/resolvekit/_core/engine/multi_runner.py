"""Multi-pack pipeline runner for cross-domain resolution."""

from __future__ import annotations

import re
import time
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Mapping,
)
from contextlib import suppress
from dataclasses import replace
from datetime import date
from functools import cached_property
from typing import Final, Literal

from resolvekit._core._retrieval_health import record_retrieval_failure
from resolvekit._core.engine.interfaces import (
    _TIMEOUT_RESULT,
    PipelineResult,
    ResolverBackend,
)
from resolvekit._core.engine.loaded_groups import LoadedGroups
from resolvekit._core.engine.name_match import NameMatching, Search
from resolvekit._core.engine.pack_scopes import names_domain, scope_packs, types_from
from resolvekit._core.engine.runner import PackRunner
from resolvekit._core.engine.settle import StoredText
from resolvekit._core.engine.suggest_rank import SuggestCandidate
from resolvekit._core.engine.tier_utils import (
    is_exact,
)
from resolvekit._core.entity_types import has_type
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.explain import NullTraceSink, TraceSink
from resolvekit._core.explain.events import EventType, TraceEvent
from resolvekit._core.explain.helpers import (
    emit_pipeline_error,
    trace_enabled,
)
from resolvekit._core.linking import BaseNormalizer, Normalizer
from resolvekit._core.linking.exact_code import check_deadline
from resolvekit._core.model import (
    EntityRecord,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.query import NormalizedText, _SpanContext
from resolvekit._core.registry import DomainPack, RoutingHints
from resolvekit._core.store import EntityStore
from resolvekit._core.store.interface import union_unless_unknown
from resolvekit._core.store.store_view import StoreView
from resolvekit._core.util.name_forms import code_beside, without_end_stop
from resolvekit._core.util.normalization import (
    NormalizationError,
    TextNormalizer,
)

_DEFAULT_NORMALIZER = TextNormalizer()
# A pack or None for any, and an entity ID.
type _Identity = tuple[str | None, str]
# The article of "the EU", before capitals only.
_ARTICLE: Final = re.compile(r"^\s*[Tt]he\s+(?=[A-Z][A-Z.&-]*\s*$)")


def _with_text(query: Query, text: str) -> Query:
    normalized = NormalizedText(original=text, normalized=text.casefold())
    return query.model_copy(update={"raw_text": text, "normalized": normalized})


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
    """Searches the loaded packs, and holds what is the same for all of them.

    The names of every pack are in one index, so a text is decided once.
    """

    def __init__(
        self,
        packs: dict[str, DomainPack],
        stores: dict[str, EntityStore],
        trace_sink: TraceSink | None = None,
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
        self.pack_normalizers = pack_normalizers if pack_normalizers is not None else {}
        self._use_prepared_normalization = use_prepared_normalization
        self._pack_code_normalizers: dict[str, Normalizer] = pack_code_normalizers or {}
        self._shown_ids: dict[tuple[str, frozenset[str]], frozenset[str]] = {}

        self.groups = LoadedGroups(stores, publishers=group_publishers)
        self._view = StoreView(list(stores.items()))

        self._runners: dict[str, PackRunner] = {}
        for pack_id, pack in packs.items():
            if pack_id not in stores:
                raise ValueError(f"No store configured for pack '{pack_id}'")
            self._runners[pack_id] = PackRunner(
                pack,
                stores[pack_id],
                groups=self.groups,
                retired=self._view.retired,
                code_normalizer=self._pack_code_normalizers.get(pack_id),
            )
        self._names = NameMatching(stores, self._runners, self._view.get_entity)

    def warm(self) -> None:
        """Build the index of names now."""
        self._names.warm()

    def close(self) -> None:
        """Close every pack's store."""
        for store in self._stores.values():
            store.close()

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

    def accepts_parent(self, parent_id: str) -> bool:
        """Whether a constraint of a loaded pack can use *parent_id* without a record."""
        return any(
            constraint.accepts_parent(parent_id)
            for runner in self._runners.values()
            for constraint in runner.constraints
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

    def exact_code_matches(
        self,
        system: str,
        value: str,
        context: ResolutionContext,
        *,
        pack_filter: frozenset[str] | None,
        deadline: float | None,
        trace: TraceSink | None = None,
    ) -> tuple[list[tuple[str | None, str]], bool]:
        """Return the owners of a code, and whether the filters left none of them."""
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
                hits, pack_filtered = runner.exact_code_matches(
                    system,
                    value,
                    self._context_in(pack_id, context),
                    shown=self._shown(pack_id, context),
                    deadline=deadline,
                    pad=pad,
                    trace=trace or self._trace,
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
        """Resolve a query across domain packs.

        Args:
            query: The resolution query
            context: Resolution context with hints and constraints
            trace_sink: Optional per-call trace sink (falls back to self._trace)
            deadline: Absolute monotonic deadline; returns ERROR/TIMEOUT if it passes
                before the search is complete.

        Returns:
            ResolutionResult with explicit status (RESOLVED, AMBIGUOUS, NO_MATCH, or ERROR).
        """
        return self.resolve_detailed(
            query, context, trace_sink=trace_sink, deadline=deadline
        ).result

    def resolve_detailed(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
        _allowed: frozenset[_Identity] | None = None,
        _most: int = 0,
        _names_in: frozenset[str] | None = None,
    ) -> PipelineResult:
        """Resolve a query across domain packs, returning every candidate.

        *_allowed* limits the search to the listed entities, each with its pack or
        with None for any pack. With *_most*, the candidates are that many of the
        closest records, and nothing is decided. *_names_in* looks the text up as a
        whole name in exactly these packs.

        Args:
            query: The resolution query
            context: Resolution context with hints and constraints
            trace_sink: Optional per-call trace sink (falls back to self._trace)
            deadline: Absolute monotonic deadline; returns ERROR/TIMEOUT if it passes
                before the search is complete.

        Returns:
            PipelineResult with result and full candidate list
        """
        trace = trace_sink if trace_sink is not None else self._trace
        try:
            context = self._with_retired_parents(context)
            if _names_in is not None:
                packs, reason = sorted(_names_in), "Name from a capability"
            else:
                packs, reason = self._select_packs(query, context)
            if trace_enabled(trace):
                trace.emit(
                    TraceEvent(
                        event_type=EventType.DECIDED,
                        source="multi_runner",
                        data={"target_packs": list(packs), "reason": reason},
                    )
                )
            search = self._search_for(
                query, context, packs, allowed=_allowed, deadline=deadline, trace=trace
            )
            details, failed = self._names.resolve(
                search, whole_only=_names_in is not None, most=_most
            )
        except ResolverClosedError:
            raise
        except TimeoutError:
            return PipelineResult(result=_TIMEOUT_RESULT, candidates=None)
        except Exception as error:
            emit_pipeline_error(trace, error)
            return PipelineResult(
                result=ResolutionResult._from_error(error), candidates=None
            )
        errors = {
            pack_id: ResolutionResult._from_error(error)
            for pack_id, error in failed.items()
            if pack_id in search.queries and self._may_hold_types(pack_id, context)
        }
        if errors:
            result = details.result.model_copy()
            result._pack_failures = tuple((p, r.reasons) for p, r in errors.items())
            result._cause = next(iter(errors.values()))._cause
            details = replace(details, result=result)
        details._set_pack_normalizations(
            tuple((p, q.normalized.normalized) for p, q in search.queries.items())
        )
        return details

    def _search_for(
        self,
        query: Query,
        context: ResolutionContext,
        packs: Iterable[str],
        *,
        deadline: float | None,
        trace: TraceSink,
        allowed: frozenset[_Identity] | None = None,
    ) -> Search:
        """Describe a search for the text of *query* in *packs*."""
        queries: dict[str, Query] = {}
        for pack_id in packs:
            with suppress(NormalizationError):
                queries[pack_id] = self._query_for_pack(pack_id, query)
        # "the EU" has the code "EU", and "AUS." the code "AUS" if none is "AUS.".
        code = _ARTICLE.sub("", query.raw_text)
        codes = [code]
        if code.isupper() and without_end_stop(code) != code:
            codes.append(without_end_stop(code))
        beside = code_beside(query.raw_text)
        return Search(
            query=query,
            text=query.normalized.normalized
            if self._use_prepared_normalization
            else query.raw_text,
            context=context,
            queries=queries,
            code_queries={
                p: [self._query_for_pack(p, _with_text(query, one)) for one in codes]
                for p in queries
            },
            beside_queries={
                p: [self._query_for_pack(p, _with_text(query, beside))] for p in queries
            }
            if beside
            else {},
            contexts={p: self._context_in(p, context) for p in queries},
            shown={p: self._searched(p, context, allowed) for p in queries},
            deadline=deadline,
            trace=trace,
        )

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

    def _select_packs(
        self, query: Query, context: ResolutionContext
    ) -> tuple[list[str], str]:
        """Return the packs to search, and why, for the trace.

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
        return sorted(self._runners), "All domains"

    def stored_text(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        deadline: float | None = None,
    ) -> StoredText:
        """Return every record that has the text of *query* as its name or code.

        Raises:
            TimeoutError: If *deadline* passes.
        """
        context = self._with_retired_parents(context)
        packs = sorted(self.packs_in_scope(query, context))
        return self._names.owners(
            self._search_for(
                query, context, packs, deadline=deadline, trace=NullTraceSink()
            )
        )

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
        leave open returns every owner.

        Raises:
            Exception: What a pack failed with, or a RuntimeError if that is unknown.
            TimeoutError: If *deadline* passes.
        """
        result = self.resolve_detailed(
            query,
            context,
            trace_sink=NullTraceSink(),
            deadline=deadline,
            _names_in=packs,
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
            return [(result.pack_id, result.entity_id)]
        if result.status is ResolutionStatus.NO_MATCH:
            # The filters leave out the best owner, and no other takes its place.
            return [
                (best.pack_id or result.pack_id or "", best.entity_id)
                for best in result.candidates[:1]
                if is_exact(best)
            ]
        return [
            (summary.pack_id or result.pack_id or "", summary.entity_id)
            for summary in (*result.candidates, *result._unlisted_exact)
            if is_exact(summary)
        ]

    def is_foreign_body(
        self, pack_id: str, entity_id: str, context: ResolutionContext
    ) -> bool:
        """Whether the entity is a body of another country than *context* names."""
        return self._names.is_foreign_body(pack_id, entity_id, context)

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

    def _is_own_record(self, pack_id: str, entity_id: str) -> bool:
        """Whether the caller's data holds the displayed name of the entity."""
        store = self._stores[pack_id]
        record = store.get_entity(entity_id)
        return record is not None and entity_id in store.lookup_user_name_exact(
            record.canonical_name_norm, {"canonical"}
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

    def retain_in_scope(
        self,
        context: ResolutionContext,
        found: Iterable[tuple[str, str]],
        *,
        deadline: float | None = None,
        trace: TraceSink | None = None,
    ) -> list[tuple[str, str]]:
        """Keep the entities that pass the filters of *context*, one pack for each.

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
            for entity_id in self._runners[pack_id].retain(
                self._context_in(pack_id, context),
                entity_ids,
                deadline=deadline,
                trace=trace,
            ):
                kept.setdefault(entity_id, pack_id)
        return [(pack_id, entity_id) for entity_id, pack_id in kept.items()]

    def admitted(
        self, context: ResolutionContext, packs: Iterable[str]
    ) -> frozenset[str]:
        """Return every ID of these packs that ``retain_in_scope`` keeps."""
        context = self._with_retired_parents(context)
        found: frozenset[str] = frozenset()
        for pack_id in sorted(packs):
            admitted = self._runners[pack_id].admitted(
                self._context_in(pack_id, context)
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
            and self._runners[pack_id].admits_all(self._context_in(pack_id, context))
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

    def suggest_named(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        fuzzy: Literal["auto", "always", "never"] = "auto",
        deadline: float | None = None,
    ) -> list[SuggestCandidate]:
        """Return what the whole text names, as ``resolve()`` reads it.

        "Germany (DEU)" is no start of a name, and names Germany.
        """
        result = self.resolve(
            query, context, trace_sink=NullTraceSink(), deadline=deadline
        )
        if ReasonCode.TIMEOUT in result.reasons:
            record_retrieval_failure(ReasonCode.TIMEOUT)
        named = (
            result.candidates[:1]
            if result.is_resolved and not result._is_partial
            else result.candidates
            if result.status is ResolutionStatus.AMBIGUOUS
            else ()
        )
        found = [
            self._runners[summary.pack_id]._suggested_name(
                summary, query.raw_text, fuzzy
            )
            for summary in named
            if summary.pack_id
        ]
        return [candidate for candidate in found if candidate is not None]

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
