"""Public API facade for resolution."""

import logging
import math
import os
import sqlite3
import sys
import threading
import time
import weakref
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, nullcontext, suppress
from dataclasses import replace
from datetime import date
from functools import cached_property, partial, wraps
from inspect import getattr_static
from pathlib import Path
from types import EllipsisType
from typing import TYPE_CHECKING, Any, Literal, cast, overload

if TYPE_CHECKING:
    from resolvekit.core.api.diagnostics import _DiagnosticsNamespace
    from resolvekit.core.api.groups import Group, GroupFinder, GroupList
    from resolvekit.core.api.info import ResolverInfo
    from resolvekit.core.api.output_view import OutputView
    from resolvekit.core.api.query.matchers import MatcherCall
    from resolvekit.core.api.query.mentions import ResolverMentionMatchers
    from resolvekit.core.byod.prepare import AugmentPrep
    from resolvekit.core.byod.result import AugmentResult
    from resolvekit.core.catalogue import Snapshot
    from resolvekit.core.catalogue.inputs import ArtifactUse
    from resolvekit.core.explain.protocol import Explainer
    from resolvekit.core.groups import PublishedList
    from resolvekit.core.model.crosswalk import Crosswalk
    from resolvekit.core.model.matcher_answers import RowAnswers
    from resolvekit.core.model.result import SuggestionResult
    from resolvekit.core.parse.result import ParseResult
    from resolvekit.core.registry import ParsePolicy
    from resolvekit.core.store import EntityStore
    from resolvekit.specs import Column, EntityType

from resolvekit.capabilities import (
    Capability,
    DefaultMatching,
    Matcher,
    ResolverProfile,
    ResolverSettings,
)
from resolvekit.capabilities._compiler import (
    BoundMatcher,
    CompiledCapabilities,
    freeze_capabilities,
)
from resolvekit.capabilities._saved import matchers_by_name, restore_matchers
from resolvekit.core._retrieval_health import retrieval_failures
from resolvekit.core._warmup import background_warmup
from resolvekit.core.api._pivot import pivot_entities, validate_scalar_pivot
from resolvekit.core.api.cache import _QueryCache
from resolvekit.core.api.entities.containment import (
    ContainmentAPI,
    output_values,
    select_container,
)
from resolvekit.core.api.entities.groups import GroupAPI
from resolvekit.core.api.entities.lookup import resolve_exact_reference
from resolvekit.core.api.entities.relations import related_entities
from resolvekit.core.api.loading import (
    _build_resolver_from_paths,
    _resolve_requested_module_paths,
)
from resolvekit.core.api.output_spec import (
    OutputSpec,
    apply_output,
    apply_target,
    check_on_missing,
    compile_output_spec,
    resolved_entity,
)
from resolvekit.core.api.query.codes import (
    CodeLookup,
    code_collision_error,
    select_ambiguous_candidate,
)
from resolvekit.core.api.query.context import (
    _normalize_domain,
    coerce_as_of,
    coerce_context,
)
from resolvekit.core.api.query.flow import ResolveFlow
from resolvekit.core.api.query.match_policy import (
    MatchPolicy,
    MinTier,
    TypePreference,
    match_policy_options,
    warn_caller,
    warn_unknown_types,
)
from resolvekit.core.api.query.operation import Operation
from resolvekit.core.api.query.prepare import QueryPreparer
from resolvekit.core.api.resolver_spec import (
    DEFAULT_CACHE_SIZE,
    DEFAULT_MAX_QUERY_LENGTH,
    ResolverSpec,
)
from resolvekit.core.api.search.suggest import SuggestFlow
from resolvekit.core.catalogue.options import (
    THRESHOLD_REPLACEMENT,
    MatchingOptions,
    OpenOptions,
    check_timeout,
)
from resolvekit.core.catalogue.options import (
    ResolverLoadOptions as _ResolverLoadOptions,
)
from resolvekit.core.catalogue.selection import CatalogueSelection, SharedDirectory
from resolvekit.core.config import UNSET, _Unset
from resolvekit.core.datapack import LoadedDataPack
from resolvekit.core.engine import (
    MultiPackRunner,
    PipelineResult,
    PipelineRunner,
    RoutingMode,
)
from resolvekit.core.engine.interfaces import _TIMEOUT_RESULT, ResolverBackend
from resolvekit.core.errors import (
    UnknownCodeSystemError,
    UnknownDomainError,
    _ambiguous_error,
    _resolution_error,
)
from resolvekit.core.explain import (
    MemoryTraceSink,
    ScorecardBuilder,
    TraceSink,
    Verbosity,
)
from resolvekit.core.explain.result_types import ExplainedResolution
from resolvekit.core.linking.containment import (
    COUNTRY_TYPE,
    HIERARCHY_TYPES,
    countries_with_code,
    counts_country_links,
)
from resolvekit.core.linking.exact_code import check_deadline
from resolvekit.core.model import (
    CandidateSummary,
    EntityRecord,
    NormalizedText,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.model.entity_attributes import (
    KNOWN_PIVOTS,
    _BundledCodeSystem,
    validate_pivot_target,
)
from resolvekit.core.model.name_grammar import parse_name_grammar
from resolvekit.core.store.sqlite import SQLiteEntityStore, SQLiteTuning
from resolvekit.core.util.lookup_input import _LookupText, coerce_lookup_input
from resolvekit.core.util.normalization import (
    NormalizationError,
    NormalizationProfile,
    TextNormalizer,
)
from resolvekit.core.util.sentinel import DEFAULT_BLOCKLIST, SentinelBlocklist

type _OmittedResolveTarget = _Unset | EllipsisType
type _ResolveTarget = (
    str | list[str] | type[EntityRecord] | None | _OmittedResolveTarget
)
type _TextTarget = Literal["iso3", "iso2", "numeric", "name", "flag", "continent"]
type _StringTargetResult = str | int | float | bool | list[str] | None
type _ResolveValue = ResolutionResult | EntityRecord | _StringTargetResult

logger = logging.getLogger(__name__)

# A query often follows at once, so the background warm-up lets it go first.
_WARMUP_DELAY_SECONDS = 0.05

# Accepted on_ambiguous policy values for resolve_id().
_ON_AMBIGUOUS_VALUES = ("raise", "null", "best")


def _on_ambiguous_error(value: object) -> str:
    """Build the ValueError message for an invalid on_ambiguous value."""
    import difflib

    msg = (
        f"on_ambiguous={value!r} is not valid; "
        f"expected one of {', '.join(repr(v) for v in _ON_AMBIGUOUS_VALUES)}"
    )
    if isinstance(value, str):
        close = difflib.get_close_matches(
            value.lower(), _ON_AMBIGUOUS_VALUES, n=1, cutoff=0.5
        )
        if close:
            msg += f"; did you mean {close[0]!r}?"
    return msg


def _validate_confidence_threshold(value: object) -> None:
    """Eagerly validate a ``confidence_threshold`` argument.

    Mirrors the eager, named validation ``timeout=`` gets: a non-numeric or
    out-of-range value raises at the call boundary instead of crashing deep in
    the parse/link pipeline only when a span happens to resolve.
    """
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"confidence_threshold={value!r} is not valid; "
            "expected a number in [0.0, 1.0] or None"
        )
    if not 0.0 <= value <= 1.0:
        raise ValueError(
            f"confidence_threshold={value!r} is out of range; "
            "expected a number in [0.0, 1.0] or None"
        )


# Shared default used when callers pass context=None.
_DEFAULT_CONTEXT = ResolutionContext()

_REMOVED_METHODS = {
    "members_of": (
        'group("G20").countries(), or group("G20").countries(to="iso3") for codes. '
        "members() also returns the members that are no country"
    ),
    "is_member": 'group("G20").contains("France")',
    "known_groups": "groups()",
}

# A column can hold a different parent in each row.
_MAX_LIMITED_LISTS = 256
# Relations whose target ``parent_ids`` can name.
_PARENT_RELATIONS = ("contained_in", "member_of", "part_of", "subsidiary_of")
assert ResolutionContext.model_config.get("frozen", False), (
    "ResolutionContext must remain frozen — _DEFAULT_CONTEXT singleton "
    "depends on it for cache key stability."
)


# ExplainedResolution is the canonical type from explain/result_types; re-exported
# here so existing importers of resolvekit.core.api.resolver.ExplainedResolution
# continue to work without change.
__all__ = ["ExplainedResolution", "Resolver"]


_resolvers: "weakref.WeakSet[Resolver]" = weakref.WeakSet()


def _reset_resolvers_after_fork() -> None:
    for resolver in list(_resolvers):
        resolver._reset_after_fork()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_resolvers_after_fork)


def _matching_options(capabilities: Sequence[Capability] | _Unset) -> MatchingOptions:
    """Freeze caller-owned sequences before discovery, row iteration or callbacks.

    Omitted capabilities stay omitted, so a subclass constructor's default applies.
    """
    if isinstance(capabilities, _Unset):
        return {}
    return {"capabilities": freeze_capabilities(capabilities)}


def _refuse_confidence_threshold[**P, T](
    replacement: str,
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Name the replacement for the removed ``confidence_threshold`` argument."""

    def decorate(constructor: Callable[P, T]) -> Callable[P, T]:
        @wraps(constructor)
        def checked(*args: P.args, **kwargs: P.kwargs) -> T:
            if "confidence_threshold" in kwargs:
                raise TypeError(
                    f"there is no confidence_threshold argument; {replacement}"
                )
            return constructor(*args, **kwargs)

        return checked

    return decorate


class Resolver:
    """High-level API for entity resolution.

    Supports two modes:
    1. Direct runner injection for advanced embedding
    2. Module/datapack loading via from_modules() or from_datapacks()

    Key methods:
        resolve / bulk / snap — name/code → EntityRecord or scalar code
        entity — code or ID → EntityRecord
        related — forward relation walk (``contained_in``, etc.)
        within — reverse geographic containment walk (``contained_in``)
        group / groups — country groups by publisher, and their members
        parse / parse_bulk — extract entity mentions from free text
        from_records / augment — bring-your-own-data

    Example (multi-pack):
        resolver = Resolver.from_modules(module_ids=["geo.countries", "org.providers"])
        result = resolver.resolve("United States")
        print(result.entity_id)  # "country/USA"

    Example (direct runner injection):
        resolver = Resolver(runner=my_pipeline_runner)
        result = resolver.resolve("US")
    """

    @_refuse_confidence_threshold("set it on the decision policy of the runner")
    def __init__(
        self,
        runner: ResolverBackend,
        *,
        normalizer: TextNormalizer | None = None,
        pack_profiles: dict[str, NormalizationProfile] | None = None,
        max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
        routing_mode: RoutingMode | None = None,
        loaded_modules: dict[str, list[LoadedDataPack]] | None = None,
        loaded_overlays: list[LoadedDataPack] | None = None,
        cache_size: int = DEFAULT_CACHE_SIZE,
        sqlite_tuning: SQLiteTuning | None = None,
        default_timeout: float | None = None,
        sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
        default_to: str | list[str] | None = None,
        on_missing: "Literal['raise','null','auto']" = "auto",
        warm: bool = True,
    ) -> None:
        """Initialize Resolver.

        Args:
            runner: Pipeline runner (single or multi-pack)
            normalizer: Optional text transform before the loaded pack's matching
                profile. Raw input remains available for code and case checks.
            pack_profiles: Domain-specific normalization profiles (optional)
            max_query_length: Maximum query length before truncation (default: 1000)
            routing_mode: How to route queries across packs: ``AUTO``,
                ``EXPLICIT``, or ``HYBRID``.
            loaded_modules: Mapping of pack_id to its loaded base modules,
                used by ``info`` to surface data versions for reproducibility.
            loaded_overlays: List of loaded overlay packs from prior
                ``augment()`` calls.  Carried forward so that chained
                ``augment()`` calls compose all overlays rather than dropping
                earlier ones.  ``None`` (default) treats the resolver as
                having no prior overlays (first-generation or base resolver).
            cache_size: LRU result cache size. Default 1024 (LRU enabled).
                Pass ``cache_size=0`` to disable.

                For multi-threaded services, build one Resolver per worker
                thread.

                Each entry is a ResolutionResult (~2-10 KB depending on candidate
                count); 1024 entries is roughly 2-10 MB per Resolver.
            sqlite_tuning: SQLite connection tuning parameters. Forwarded by
                ``from_*``/``auto`` constructors at store-construction time;
                when ``None`` they use ``SQLiteTuning()`` defaults
                (pool_size=2, cache_size_mb=8, mmap_size_mb=128).
                Pass-through here is for symmetry; the runtime path of
                ``__init__`` does not consume it (the runner already holds
                pre-built stores).
            default_timeout: Default per-call timeout in seconds.  Per-call
                ``timeout=`` overrides this value.  ``None`` means no limit.
                Any other value must be positive and finite.
                ``parse()`` and ``parse_bulk()`` do not use it.
            sentinel_blocklist: Set of normalized forms that are treated as
                placeholder / junk input and returned as NO_MATCH without
                consulting the pipeline.  Defaults to
                :data:`~resolvekit.core.util.sentinel.DEFAULT_BLOCKLIST`
                (covers "unknown", "n/a", "null", "999", etc.).

                To extend the defaults::

                    from resolvekit.core.util.sentinel import SentinelBlocklist
                    blocklist = SentinelBlocklist(extra={"lorem", "ipsum"})
                    resolver = Resolver.auto(sentinel_blocklist=blocklist)

                To disable the blocklist entirely::

                    resolver = Resolver.auto(sentinel_blocklist=None)
            default_to: Default output code system or name variant for
                ``resolve()``/``bulk()``/``snap()``.  A string (e.g. ``"iso3"``)
                or list of strings for a fallback chain (e.g. ``["iso3","name"]``).
                ``None`` (default) returns raw ``ResolutionResult`` (legacy).
            on_missing: Miss policy for the default output chain.
                ``"auto"`` (default) = raise for scalar ``resolve()``/``snap()``,
                null + ``UserWarning`` for ``bulk()``.
                ``"raise"`` = always raise ``OutputMissingError`` on miss.
                ``"null"`` = always return ``None`` on miss.
            warm: When ``True`` (default), start a background daemon thread
                immediately after construction that calls the runner's
                ``warm()`` to pre-build any lazily-constructed indexes (e.g.
                the geo large-tier SymSpell index on remote-data installs,
                which can take ~6 s).  Queries that arrive mid-build simply
                block on the per-source build lock for the remainder of the
                build.  Pass ``False`` to restore the previous fully-lazy
                behaviour.
        """
        check_on_missing(on_missing)
        self._runner = runner
        self._normalizer = normalizer or TextNormalizer()
        self._directories: list[SharedDirectory] = []
        self._leases = ExitStack()
        self._readers: tuple[SQLiteEntityStore, ...] = ()
        self._pack_profiles = pack_profiles or {}
        self._max_query_length = max_query_length
        self._routing_mode = routing_mode
        self._loaded_modules = loaded_modules or {}
        self._loaded_overlays: list[LoadedDataPack] = loaded_overlays or []
        self._compiled: CompiledCapabilities | None = None
        self._profile: ResolverProfile | None = None
        self._pack_types: dict[str, type] = {}
        self._artifact_uses: tuple[ArtifactUse, ...] = ()
        from resolvekit.core.datapack import retained_composition_cache

        self._retained_composition_cache = retained_composition_cache()
        self._selection = CatalogueSelection(
            tuple(pack for packs in self._loaded_modules.values() for pack in packs),
            tuple(self._loaded_overlays),
        )
        self._sentinel_blocklist = sentinel_blocklist
        self._options = OpenOptions(
            routing_mode=routing_mode or RoutingMode.AUTO,
            trace=False,
            normalizer=normalizer,
            max_query_length=max_query_length,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            sentinel_blocklist=sentinel_blocklist,
            default_to=tuple(default_to)
            if isinstance(default_to, list)
            else default_to,
            on_missing=on_missing,
            warm=warm,
        )
        self._default_timeout = self._options.default_timeout
        self._call_lock = threading.Lock()
        self._warm_lock = threading.RLock()
        self._active_calls = 0
        self._closed = False
        self._query_cache: _QueryCache | None = (
            _QueryCache(maxsize=cache_size) if cache_size > 0 else None
        )

        self._pack_normalizers = (
            runner.pack_normalizers
            if isinstance(runner, MultiPackRunner) and runner.pack_normalizers
            else {
                pack_id: TextNormalizer(profile)
                for pack_id, profile in self._pack_profiles.items()
            }
        )

        # Collaborators — constructed once, reused across all calls.
        self._query_preparer = QueryPreparer(
            runner=runner,
            normalizer=self._normalizer,
            pack_normalizers=self._pack_normalizers,
            max_query_length=max_query_length,
            default_context=_DEFAULT_CONTEXT,
        )
        self._code_lookup = CodeLookup(runner=runner)
        self._group_api = GroupAPI(runner=runner)
        self._containment_api = ContainmentAPI(runner=runner)
        self._resolve_flow = ResolveFlow(
            runner=runner,
            query_preparer=self._query_preparer,
            prefer_group=self._group_api.apply_group_preference_tiebreak,
            code_lookup=self._code_lookup,
            cache=self._query_cache,
            max_query_length=max_query_length,
        )

        # Compile only after the loaded names are available.
        target = self._options.default_to
        self._output_spec: OutputSpec | None = (
            self._compile_output(
                list(target) if isinstance(target, tuple) else target, on_missing
            )
            if target is not None
            else None
        )

        # SuggestFlow is constructed after _output_spec so it can thread
        # the compiled default spec without re-compiling it.
        self._suggest_flow = SuggestFlow(
            runner=runner,
            query_preparer=self._query_preparer,
            max_query_length=max_query_length,
            default_output_spec=self._output_spec,
        )

        _resolvers.add(self)
        if warm:
            self._start_background_warmup()

    def _use_matchers(
        self, matchers: tuple[BoundMatcher, ...], runner: MultiPackRunner
    ) -> None:
        """Ask *matchers* in resolve(). The loader calls this once, on opening."""
        from resolvekit.core.api.query.matchers import MatcherStep

        self._resolve_flow.matchers = MatcherStep(
            matchers,
            runner=runner,
            code_lookup=self._code_lookup,
            query_preparer=self._query_preparer,
            prefer_group=self._group_api.apply_group_preference_tiebreak,
        )

    def _ask_matchers(
        self,
        rows: "Sequence[tuple[str, ResolutionContext | None, frozenset[str] | None]]",
        *,
        suggestions: bool = True,
        deadline: float | None = None,
        call: "MatcherCall | None" = None,
    ) -> "list[RowAnswers | None]":
        """Ask the custom matchers about many rows before matching any of them.

        Pass each item as ``matcher_answers=`` to ``_resolve_inner`` or
        ``_resolve_input`` for its row, which then asks nothing.

        Args:
            rows: Text, context and domains of each row.
            suggestions: Whether to ask inexact matchers. A call with ``min_tier``
                refuses every suggestion.
            deadline: Monotonic time after which no further call starts.
            call: Earlier questions to continue, whose replies are used again.

        Returns:
            The answers in row order. The item is None for a row that is decided
            without matching, such as blank or blocklisted text, and for every row
            of a resolver without matchers.

        Raises:
            TimeoutError: If *deadline* passes.
        """
        from resolvekit.core.util.normalization import NormalizationError

        asked: list[RowAnswers | None] = [None] * len(rows)
        matchers = self._resolve_flow.matchers
        if matchers is None:
            return asked
        prepared = {}
        for index, (text, context, domains) in enumerate(rows):
            if not text.strip() or self._sentinel_result(text) is not None:
                continue
            with suppress(NormalizationError):
                prepared[index] = self._query_preparer.prepare_query(
                    text, context, domains
                )
        answers = matchers.ask(
            list(prepared.values()),
            suggestions=suggestions,
            deadline=deadline,
            call=call,
        )
        for index, answer in zip(prepared, answers, strict=True):
            asked[index] = answer
        return asked

    def _reset_after_fork(self) -> None:
        # Only the forking thread survives, so inherited locks may never be
        # released and other threads' operations will never finish.
        self._call_lock = threading.Lock()
        self._warm_lock = threading.RLock()
        self._active_calls = 0
        if self._query_cache is not None:
            self._query_cache.reset_after_fork()

    def _start_background_warmup(self) -> None:
        """Start lazy index builds once the resolver is ready for use."""
        if not self._options.warm:
            self._options = replace(self._options, warm=True)
        runner_warm = getattr(self._runner, "warm", None)
        if not callable(runner_warm):
            return

        reference = weakref.ref(self)

        def _warm_runner() -> None:
            time.sleep(_WARMUP_DELAY_SECONDS)
            # Holding the resolver while waiting would keep a dropped one open.
            if (resolver := reference()) is None:
                return
            try:
                with background_warmup():
                    resolver._warm_runner(runner_warm)
            except Exception:
                logger.debug(
                    "Background warm-up failed. Sources will build lazily on first use.",
                    exc_info=True,
                )

        threading.Thread(
            target=_warm_runner, name="resolvekit-warm", daemon=True
        ).start()

    def close(self) -> None:
        """Release resources held by the resolver.

        Closes all stores owned by the underlying runner and evicts their
        automaton-cache entries so stores can be GC'd after close.
        Safe to call multiple times (idempotent).
        New queries raise RuntimeError as soon as close is requested. An
        already admitted query, including all of its rows or spans, retains
        the runtime until it finishes. A query blocked on an exhausted
        connection pool is cancelled so a borrowed iterator cannot stall
        shutdown. The last caller performs cleanup.

        A forked child can query and close an inherited resolver. Closing it
        there releases the child's connections and keeps the parent's files.
        """
        with self._call_lock:
            if self._closed:
                return
            self._closed = True
            active = self._active_calls
        for reader in self._readers:
            reader.stop_waiting()
        # Warm-up and query callbacks can depend on one another. The last
        # operation owns cleanup, so close never waits for application code.
        if not active:
            self._close_runtime()

    def _close_runtime(self) -> None:
        # Evict automaton-cache entries for every store this resolver owns
        # so the module-level cache does not strong-ref stores indefinitely.
        import contextlib

        # Only parse() loads these modules, and they have no entries before that.
        caches = [
            module
            for name in ("automaton", "spelling")
            if (module := sys.modules.get(f"resolvekit.core.parse.{name}"))
        ]
        try:
            for pack_id in self._runner.available_packs:
                with contextlib.suppress(ValueError, AttributeError):
                    store = self._runner.store_for_domain(pack_id)
                    for module in caches:
                        module.invalidate(store)
        finally:
            with self._leases:
                self._runner.close()

    def _retain_directory(self, directory: SharedDirectory) -> None:
        # Store iterators can outlive close(). The last pool to drain owns cleanup.
        for reader in self._readers:
            reader.on_drained(directory.acquire())
        if not self._readers:
            # An injected runner exposes no pools, so close() frees the files.
            self._leases.callback(directory.acquire())
        self._directories.append(directory)

    def warm(self) -> None:
        """Build all lazily-constructed indexes now, synchronously.

        Blocks until every source's internal index (e.g. the SymSpell
        dictionary and the accented place names) has been built.  Safe to call concurrently with the
        background warm-up thread started by ``__init__``: the built-in
        runners lock each source's build, and calls to any other backend's
        ``warm()`` run one at a time.  Useful for servers and batch
        jobs that want to ensure full performance before handling the first
        real request.

        Note: constructing a Resolver with the default ``warm=True`` already
        starts a background warm-up; call this method when you need to block
        until that warm-up is complete.
        """
        runner_warm = getattr(self._runner, "warm", None)
        if callable(runner_warm):
            self._warm_runner(runner_warm)

    def _warm_runner(self, runner_warm: Callable[[], None]) -> None:
        # The built-in runners lock per source, so an explicit warm() can overtake
        # the background one. Other backends never get overlapping calls.
        overlaps = getattr(runner_warm, "__func__", None) in (
            MultiPackRunner.warm,
            PipelineRunner.warm,
        )
        with Operation(self), nullcontext() if overlaps else self._warm_lock:
            runner_warm()

    def __enter__(self) -> "Resolver":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def diagnostics(self) -> "_DiagnosticsNamespace":
        """Diagnostics namespace: ``inspect``, ``search``, ``cache.info``, ``cache.clear``.

        Example::

            report = resolver.diagnostics.inspect("United States")
            candidates = resolver.diagnostics.search("US", top_k=5)
            info = resolver.diagnostics.cache.info()
            resolver.diagnostics.cache.clear()
        """
        from resolvekit.core.api.diagnostics import _DiagnosticsNamespace

        return _DiagnosticsNamespace(self)

    def _search_internal(
        self,
        text: str,
        *,
        top_k: int = 10,
        domain: str | list[str] | None = None,
        context: ResolutionContext | None = None,
        allowed_identities: frozenset[tuple[str | None, str]] | None = None,
        with_records: bool = True,
        deadline: float | None = None,
    ) -> list[CandidateSummary]:
        """Search for ``diagnostics.search`` and ``snap``."""
        from resolvekit.core.api.search.ranked import ranked_search

        return ranked_search(
            self._runner,
            self._query_preparer,
            text,
            top_k=top_k,
            domain=domain,
            context=context,
            allowed_identities=allowed_identities,
            with_records=with_records,
            deadline=deadline,
        )

    def _resolve_label(
        self,
        text: str,
        *,
        context: ResolutionContext | None = None,
        timeout: float | None = None,
        normalized_domain: frozenset[str] | None = None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        """Resolve a nested label using the outer operation's admission.

        Labels are not the text that a caller resolves, so matchers are not asked.
        """
        value = coerce_lookup_input(text)
        if value is None:
            return self._invalid_query_result(ReasonCode.INVALID_QUERY)
        options: dict[str, Any] = {}
        if self._resolve_flow.matchers is not None:
            options["use_matchers"] = False
        return self._resolve_inner(
            value,
            normalized_domain=normalized_domain,
            context=context,
            include_entity=False,
            # A deadline or an infinite budget overrides the default timeout.
            timeout=None
            if deadline is not None or timeout == math.inf
            else self._lookup_timeout(timeout),
            deadline=deadline,
            **options,
        )

    def _resolve_one(
        self,
        text: str,
        *,
        context: ResolutionContext | None,
        deadline: float | None = None,
        matcher_answers: "RowAnswers | None" = None,
        built: ResolutionResult | None = None,
    ) -> ResolutionResult:
        """Link a detected mention within its owning document operation."""
        return self._resolve_inner(
            text,
            normalized_domain=None,
            context=context,
            include_entity=False,
            timeout=None,
            deadline=deadline,
            _self_ref=weakref.ref(self),
            matcher_answers=matcher_answers,
            built=built,
            **self._match_rules(None, UNSET),
        )

    # ------------------------------------------------------------------
    # ParseBackend protocol adapters
    # ------------------------------------------------------------------

    @property
    def pack_normalizers(self) -> dict[str, "TextNormalizer"]:
        """Per-pack ``TextNormalizer`` instances keyed by pack ID."""
        return self._pack_normalizers

    def _parse_policy_for(self, pack_id: str) -> "ParsePolicy":
        from resolvekit.core.registry.parsing import _resolve_parse_policy

        get_pack = getattr(self._runner, "_pack_definition", None)
        pack = get_pack(pack_id) if callable(get_pack) else None
        return _resolve_parse_policy(pack_id, self.pack_normalizers.get(pack_id), pack)

    @property
    def available_packs(self) -> frozenset[str]:
        """Set of pack IDs loaded in this resolver."""
        return self._runner.available_packs

    def store_for(self, pack_id: str) -> "EntityStore":
        """Return the ``EntityStore`` backing *pack_id*.

        Delegates to ``store_for_domain``; raises ``ValueError`` when not found.
        """
        return self.store_for_domain(pack_id)

    def data_version_summary(self) -> str:
        """Return the opaque data-version string, or empty string."""
        return self._summary_data_version() or ""

    @property
    def domains(self) -> list[str]:
        """Return sorted list of available domain pack IDs."""
        return sorted(self._runner.available_packs)

    @property
    def info(self) -> "ResolverInfo":
        """Structured information about this resolver's configuration.

        Returns a :class:`~resolvekit.core.api.info.ResolverInfo` typed
        object with attribute access.  Use ``resolver.info.data_version``
        instead of the old ``resolver.info()["data_version"]``.

        Returns:
            :class:`~resolvekit.core.api.info.ResolverInfo` instance.
        """
        from resolvekit import __version__
        from resolvekit.core.api.info import build_resolver_info
        from resolvekit.core.api.modules import modules as _list_modules

        mode = self._routing_mode.value if self._routing_mode else "auto"
        cache_info = self._query_cache.info() if self._query_cache is not None else None
        try:
            modules_catalog = tuple(_list_modules())
        except Exception:
            modules_catalog = ()

        return build_resolver_info(
            domains=tuple(self.domains),
            routing_mode=mode,
            max_query_length=self._max_query_length,
            closed=self._closed,
            resolvekit_version=__version__,
            loaded_modules=self._loaded_modules,
            data_version=self._summary_data_version(),
            cache_info=cache_info,
            modules_catalog=modules_catalog,
        )

    def available_entity_types(self) -> frozenset[str]:
        """Return the fine-grained entity types declared by loaded packs.

        Returns dotted types such as ``"geo.country"`` — the same granularity
        ``ResolutionContext(entity_types=...)`` accepts and that
        :func:`resolvekit.modules` reports — so callers can feed the result
        straight into a refinement query.

        Resolvers built from the bundled catalog (``lite()``, ``auto()``,
        ``from_modules()``) report full types from the module manifest. A
        resolver built from raw datapack paths that are absent from the
        manifest falls back to the coarse domain prefixes the runner declares
        (e.g. ``"geo"``).
        """
        full = self._full_entity_types
        return full if full is not None else self._runner.available_entity_types

    def _match_rules(
        self, min_tier: MinTier | None, prefer_types: TypePreference
    ) -> dict[str, Any]:
        """Validate both rules, warning about a type that no loaded module has."""
        options = match_policy_options(
            min_tier, prefer_types, default=self._preferred_types
        )
        if prefer_types is not None and not isinstance(prefer_types, _Unset):
            self._warn_unknown_types(
                {kind for _, kind in options["policy"].preferred}, "prefer_types"
            )
        return options

    def _warn_unmatchable_context(
        self,
        context: ResolutionContext | None,
        text: str,
        *,
        deadline: float | None = None,
        checked: set[tuple[str, str]] | None = None,
    ) -> bool:
        """Warn about entity types, parents and a country that nothing loaded has.

        Does nothing when *text* is answered without a lookup, because the check
        reads the store.

        Args:
            context: The context of a row.
            text: The text of the row.
            deadline: When to stop.
            checked: The types and parents that the call has checked. The check leaves
                them out, and adds the new ones.

        Returns:
            Whether the check is done, so that a context needs it only once.

        Raises:
            GroupCoverageError: If a parent is a group whose list does not go back to
                ``as_of``. The pipeline would report this error, and the two below, as
                an internal error.
            AmbiguousGroupError: If a parent is a name that several groups have.
            ValueError: If a ``member_of`` link in the user's data has a bad date.
        """
        if context is None or not (
            context.entity_types or context.parent_ids or context.country
        ):
            return True
        if self._answers_without_data(text, deadline):
            return False
        checked = set() if checked is None else checked
        kinds = context.entity_types and {
            kind
            for kind in context.entity_types
            if ("entity_types", kind) not in checked
        }
        if kinds and (known := self._full_entity_types) is not None:
            if self._loaded_overlays:
                # augment() gives a new entity its domain as the type.
                known |= self._loaded_modules.keys()
            warn_unknown_types(
                self._unmatchable_types(frozenset(kinds), known),
                available=known,
                argument="entity_types",
                allow_prefix=False,
                catalogue=lambda: self._catalogue_modules_by_type,
            )
            checked.update(("entity_types", kind) for kind in kinds)
        if not self._loaded_modules:
            return True
        if context.parent_ids and context.as_of is not None:
            # The pipeline reports a failing store.
            with suppress(sqlite3.Error):
                self._group_finder.check_parents(context.parent_ids, context.as_of)
        for parent in context.parent_ids or ():
            if parent in self._found_parents or ("parent_ids", parent) in checked:
                continue
            if deadline is not None and time.monotonic() >= deadline:
                break
            try:
                if isinstance(
                    self._runner, MultiPackRunner
                ) and self._runner._accepts_parent(parent):
                    if context.as_of is None:
                        self._group_finder.check_parents((parent,), None)
                    self._found_parents.add(parent)
                    continue
                # A parent can be a link target that only another module describes.
                found = self._runner.get_entity(parent) is not None or any(
                    self._runner.get_reverse_relations(
                        entity_id=parent, relation_type=relation
                    )
                    for relation in _PARENT_RELATIONS
                )
            except sqlite3.Error:
                # Unknown. The pipeline reports the failing store.
                continue
            if found:
                self._found_parents.add(parent)
            else:
                warn_caller(f"parent_ids: no loaded module has the entity {parent!r}")
                checked.add(("parent_ids", parent))
        country = context.country
        if (
            country
            and ("country", country) not in checked
            and not self._has_country(country, deadline)
        ):
            warn_caller(
                f"country: no loaded module has a country with the code {country!r}"
            )
            checked.add(("country", country))
        return True

    def _has_country(self, code: str, deadline: float | None) -> bool:
        """Whether a loaded country has the *code*, or the check cannot tell."""
        if code in self._found_countries:
            return True
        if deadline is not None and time.monotonic() >= deadline:
            return True
        try:
            packs = self._country_packs
            found = not packs or any(
                countries_with_code(code, self._runner.store_for_domain(pack))
                for pack in packs
            )
        except sqlite3.Error:
            # Unknown. The pipeline reports the failing store.
            return True
        if found:
            self._found_countries.add(code)
        return found

    def _warn_parent_terms(self, parents: Iterable[str]) -> None:
        """Warn once about the lists of the parents of one call that are not open."""
        lists = [
            published
            for parent in parents
            for published in self._limited_lists_of(parent)
        ]
        if lists:
            from resolvekit.core.api.groups import warn_terms

            warn_terms(lists)

    def _limited_lists_of(self, parent: str) -> "tuple[PublishedList, ...]":
        """Return the lists that a parent stands for and that are not open."""
        lists = self._limited_lists.get(parent)
        if lists is None:
            lists = ()
            try:
                if isinstance(
                    self._runner, MultiPackRunner
                ) and self._runner._accepts_parent(parent):
                    lists = self._group_finder.limited_lists(parent)
            except sqlite3.Error:
                return ()  # Unknown. The pipeline reports the failing store.
            except ValueError:
                pass  # A name of several groups, which stands for none of them.
            if len(self._limited_lists) >= _MAX_LIMITED_LISTS:
                self._limited_lists.clear()
            self._limited_lists[parent] = lists
        return lists

    def _answers_without_data(self, text: str, deadline: float | None) -> bool:
        """Whether the budget is spent, or no pack has anything left to look up."""
        if not text.strip() or (deadline is not None and time.monotonic() >= deadline):
            return True
        text = text[: self._max_query_length]
        for pack_id in self._runner.available_packs:
            with suppress(NormalizationError):
                if self._query_preparer.normalize(text, pack_id).normalized:
                    return False
        return True

    def _unmatchable_types(
        self, requested: frozenset[str], known: frozenset[str]
    ) -> frozenset[str]:
        """Return the requested types that no loaded type satisfies."""
        unknown = requested - known
        if not unknown:
            return unknown
        widenings = [
            widen
            for pack_id in self._loaded_modules
            if (widen := self._parse_policy_for(pack_id).compatible_types)
        ]
        return frozenset(
            kind
            for kind in unknown
            if not any(widen(kind) & known for widen in widenings)
        )

    @cached_property
    def _catalogue_modules_by_type(self) -> dict[str, str]:
        """Map each entity type in the catalogue to the module that holds it."""
        from resolvekit.core.api.modules import modules as _list_modules

        return {kind: m.module_id for m in _list_modules() for kind in m.entity_types}

    @cached_property
    def _found_parents(self) -> set[str]:
        """Parent IDs already found, so that repeated calls do not read the store."""
        return set()

    @cached_property
    def _found_countries(self) -> set[str]:
        """Country codes already found, so that repeated calls do not read the store."""
        return set()

    @cached_property
    def _country_packs(self) -> frozenset[str]:
        """The loaded domains that hold countries."""
        # One name is enough. Listing the countries would read every record.
        kinds = frozenset({COUNTRY_TYPE})
        return frozenset(
            pack
            for pack in self._runner.available_packs
            if any(
                True
                for _ in self._runner.store_for_domain(pack).iter_names(
                    entity_type_prefixes=kinds
                )
            )
        )

    @cached_property
    def _limited_lists(self) -> dict[str, "tuple[PublishedList, ...]"]:
        """What ``_limited_lists_of`` found for the last parents."""
        return {}

    @cached_property
    def _preferred_types(self) -> frozenset[tuple[str, str]]:
        """The types that ``PreferTypes`` selects, each with its domain."""
        if self._compiled is None:
            return frozenset()
        return self._compiled.preferred_types

    def _warn_unknown_types(self, kinds: Collection[str], name: str) -> None:
        if kinds and (known := self._full_entity_types) is not None:
            warn_unknown_types(kinds, available=known, argument=name)

    @cached_property
    def _full_entity_types(self) -> frozenset[str] | None:
        """Map every loaded module to its manifest entity types.

        Returns ``None`` when any loaded module is missing from the manifest
        (e.g. raw ``from_datapacks`` paths), signalling the caller to fall back
        to the runner's coarse prefixes rather than report mixed granularity.
        """
        from resolvekit.core.api.modules import modules as _list_modules

        loaded_ids = {
            module.metadata.module_id
            for modules in self._loaded_modules.values()
            for module in modules
        }
        if not loaded_ids:
            return None
        by_id = {info.module_id: info.entity_types for info in _list_modules()}
        if not loaded_ids <= by_id.keys():
            return None
        types: set[str] = set()
        for module_id in loaded_ids:
            types.update(by_id[module_id])
        return frozenset(types) if types else None

    def code_systems(self) -> frozenset[str]:
        """Return all code system names known to loaded packs."""
        return self._runner.available_code_systems

    def _attribute_names(self) -> frozenset[str]:
        """Return all attribute names in the loaded data.

        The first call reads every entity's attributes, so callers ask only
        about a name that they have not found elsewhere.
        """
        return self._runner.available_attributes

    def _compile_output(self, output: str | list[str], on_missing: str) -> OutputSpec:
        """Compile an output chain against the names in the loaded data."""
        return compile_output_spec(
            output,
            on_missing,
            known_systems=self.code_systems(),
            known_attributes=self._attribute_names,
        )

    def names(
        self, *, domain: str | list[str] | None = None
    ) -> Iterator[tuple[str, str]]:
        """Iterate over the stored names, as written, with their entity IDs.

        Use it to build an index of names for a :class:`Matcher`, or to compare the
        loaded names with another list. An entity has one pair for each of its
        names. The order is not specified, and a pair can occur more than once.

        Args:
            domain: Restrict the names to these domains, whichever routing mode the
                resolver uses. ``None`` (default) covers every loaded domain.

        Returns:
            An iterator over ``(name, entity_id)``. Read it before closing the
            resolver.

        Raises:
            RuntimeError: If the resolver has been closed.
            UnknownDomainError: If ``domain`` names a domain that is not loaded.
        """
        with Operation(self):
            domains = _normalize_domain(domain)
            available = self._runner.available_packs
            if domains is None:
                domains = available
            if unknown := sorted(domains - available):
                raise UnknownDomainError(unknown, sorted(available))
            stores = [self._runner.store_for_domain(pack) for pack in sorted(domains)]
        return (
            (value, entity_id)
            for store in stores
            for _, entity_id, _, value in cast(
                "Iterator[tuple[str, str, str, str]]",
                store.iter_names(with_name_meta=True),
            )
        )

    def _validate_parse_domain(self, domain: str | list[str] | None) -> None:
        """Reject unknown ``domain`` names for parse(), mirroring resolve().

        ``parse()`` detects over every loaded pack regardless of routing mode,
        so an unknown name is always a caller typo. The parse engine silently
        intersects requested domains with the available packs; validating here
        surfaces a typo as ``UnknownDomainError`` instead of an empty result
        indistinguishable from "no entities found".
        """
        if domain is None:
            return
        requested = _normalize_domain(domain)
        if not requested:
            return
        available = self._runner.available_packs
        if not available:
            return
        unknown = sorted(requested - available)
        if unknown:
            raise UnknownDomainError(unknown, sorted(available))

    # ------------------------------------------------------------------
    # Groups, delegated to core.api.groups
    # ------------------------------------------------------------------

    @cached_property
    def _group_finder(self) -> "GroupFinder":
        from resolvekit.core.api.groups import GroupFinder

        return GroupFinder(self)

    def group(
        self,
        name: str,
        *,
        source: str | None = None,
        as_of: date | str | None = None,
    ) -> "Group":
        """Return one publisher's definition of a group, with its members.

        A name must match exactly, apart from case and spaces. Any name that
        the loaded packs store for the group works too, and the entity ID of a region
        opens the group that defines it.

        A list whose source does not allow every use gives a ``GroupTermsWarning``
        that names its terms, once for each call. ``Group.reuse`` has them too, and
        ``groups(reuse="open")`` lists the groups without such terms.

        Args:
            name: Name, abbreviation or ID, such as "Africa", "EU", "groups/NATO" or
                the ID that ``resolve_id("Africa")`` returns.
            source: Who defines the group, such as "World Bank", "UN M.49" or "World
                Bank income groups". Needed only when several publishers have the name
                and none is the default. The UN's M.49 list is the default for
                regions.
            as_of: Date for the members. None means today. Takes a ``datetime.date``,
                a ``numpy.datetime64`` or an ISO-8601 string. A year is an error, because
                members change during a year. A group whose members never change, such
                as "EU28", ignores the date with a ``UserWarning``.

        Raises:
            GroupNotFoundError: If no group has the name, or none in the source.
            AmbiguousGroupError: If several groups have the name. The message has the
                call for each.
            UnknownGroupSourceError: If no publisher or list has the source's name.
            GroupCoverageError: If the list does not go back to ``as_of``.
            ValueError: If ``as_of`` is a year, a month or no valid date.
            RuntimeError: If the resolver has been closed.
        """
        with Operation(self):
            return self._group_finder.group(
                name, source=source, as_of=coerce_as_of(as_of)
            )

    def groups(
        self,
        name: str | None = None,
        *,
        source: str | None = None,
        member: str | None = None,
        as_of: date | str | None = None,
        reuse: Literal["open", "restricted", "unstated"] | None = None,
    ) -> "GroupList":
        """Return the groups that match every argument, or all of them.

        The table has a column with the terms of each source. The groups give no
        ``GroupTermsWarning``, here or when they are used, except in ``within()``.

        Args:
            name: Name of the group. Gives each publisher's definition of it.
            source: Publisher or list, as in ``group()``.
            member: A country or other member, by any text that ``resolve()`` takes or
                by entity ID. A publisher's own name or code for a line that is no
                country works too, such as "Indus Basin". Gives the groups that it
                belongs to.
            as_of: Date for the members. None means today. Lists that do not go back
                to the date are left out, with a ``UserWarning``.
            reuse: What the terms of the source must allow. ``"open"`` is any use,
                including commercial use, with credit at most. ``"restricted"`` asks
                for permission for some use. ``"unstated"`` means that the source gives
                no terms. Groups in your own data have no terms, so they are left out.
                With ``name`` or ``source``, a ``UserWarning`` names each list that is
                left out and its terms.

        Returns:
            A sequence of groups that prints as a table.

        Raises:
            GroupNotFoundError: If no group has the name, or none in the source.
            UnknownGroupSourceError: If no publisher or list has the source's name.
            GroupCoverageError: If no list with the name goes back to ``as_of``.
            EntityNotFoundError: If ``member`` matches no entity.
            AmbiguousResolutionError: If ``member`` matches several entities.
            ValueError: If ``as_of`` is a year, a month or no valid date, or ``reuse`` is
                none of its values.
            RuntimeError: If the resolver has been closed.
        """
        with Operation(self):
            return self._group_finder.groups(
                name,
                source=source,
                member=member,
                as_of=coerce_as_of(as_of),
                reuse=reuse,
            )

    @overload
    def group_of(
        self,
        values: str | float | None,
        *,
        source: str,
        as_of: date | str | None = None,
        from_system: str | None = None,
    ) -> str | None: ...
    @overload
    def group_of(
        self,
        values: list[Any],
        *,
        source: str,
        as_of: Any = None,
        from_system: str | None = None,
    ) -> list[str | None]: ...
    @overload
    def group_of(
        self,
        values: Any,
        *,
        source: str,
        as_of: Any = None,
        from_system: str | None = None,
    ) -> Any: ...
    def group_of(
        self,
        values: Any,
        *,
        source: str,
        as_of: Any = None,
        from_system: str | None = None,
    ) -> Any:
        """Return the name of the group that holds each value, in one published list.

        ``group_of(df["country"], source="World Bank income groups")`` labels each row
        with its income group. A list with one group tells who was a member on the date
        of each row: ``group_of(countries, source="EU Member states", as_of=dates)``.

        The World Bank's income groups are the ones in force on ``as_of``, and a new
        classification starts on 1 July. The Bank's own table by data year gives for
        2010 the groups that came into force on 1 July 2011. For that reading pass
        ``as_of=[f"{year + 1}-07-01" for year in years]``.

        Values are read as in ``Group.contains``, and a warning names those read by
        correcting their spelling. It also names a publisher's code that another
        member of the list has too, such as the World Bank's "CHI". In the World Bank's
        lists, "YUG" and "SUN" mean the country that the list had on the date.

        One ``UserWarning`` counts the rows that have no group because the value was
        not recognized, could mean several places or is a line for no single country,
        because of the date, or because the publisher puts the country in none of its
        groups. A list with one group gives None for other countries without a warning.

        A list whose source does not allow every use gives a ``GroupTermsWarning``
        that names its terms, once for each call.

        Args:
            values: One value, or a column of them in any shape that ``bulk()`` takes.
            source: The list, such as "World Bank income groups". It has to have each
                country in one group at most on any date.
            as_of: One date, or a column with a date for each value, by position. Takes
                dates, datetimes and ISO-8601 strings. None means today. A year is an
                error, because groups change during a year.
            from_system: Code system of the values, such as ``"iso3"`` or ``"iso_numeric"``.
                Needed for codes that are numbers.

        Returns:
            A name or None for one value. For a column, the same shape, with the index
            and name kept.

        Raises:
            UnknownGroupSourceError: If no publisher or list has the source's name.
            GroupCoverageError: If one date is given and the list starts after it. In
                a column, such rows are None, with a warning.
            ValueError: If the source has several lists, or a list that has a country
                in two groups. If a value is a number and ``from_system`` is not
                given. If ``as_of`` is a year, a month, a week, no date, or a column of
                another length.
            TypeError: If ``as_of`` holds something else, such as a pandas ``Period``.
            UnknownCodeSystemError: If no loaded pack has the code system.
            RuntimeError: If the resolver has been closed.
        """
        with Operation(self):
            return self._group_finder.group_of(
                values, source=source, as_of=as_of, from_system=from_system
            )

    if not TYPE_CHECKING:
        # Hidden from type checkers, which would accept every name because of it.
        def __getattr__(self, name: str) -> object:
            if name in _REMOVED_METHODS:
                raise AttributeError(
                    f"Resolver.{name}() is removed; use {_REMOVED_METHODS[name]}"
                )
            # Raises the usual error, or the one that a property raised.
            return object.__getattribute__(self, name)

    def __repr__(self) -> str:
        domains = self.domains
        mode = self._routing_mode.value if self._routing_mode else "auto"
        state = "closed" if self._closed else "open"
        data_version = self._summary_data_version()
        return (
            f"Resolver(domains={domains}, routing='{mode}', "
            f"state='{state}', data_version={data_version!r})"
        )

    def _summary_data_version(self) -> str | None:
        """Summary CalVer across all loaded modules, mirroring ``info.data_version``."""
        ordered = [
            module.metadata
            for pack_id in sorted(self._loaded_modules)
            for module in sorted(
                self._loaded_modules[pack_id], key=lambda m: m.module_id
            )
        ]
        return next(
            (m.data_version for m in ordered if m.data_version),
            next((m.datapack_id for m in ordered), None),
        )

    @property
    def capabilities(self) -> tuple[Capability, ...]:
        """Frozen declarations, suitable for extending a selection on a variant."""
        if self._compiled is None:
            raise ValueError("An injected runner has no declared capabilities")
        return self._options.capabilities or (DefaultMatching(),)

    def _profile_settings(self) -> ResolverSettings:
        """Describe the open options. The loader calls this once, on opening."""
        options = self._options
        normalizer = self._normalizer
        blocklist = options.sentinel_blocklist
        # A subclass can block by any rule, so only the built-in class is counted.
        if blocklist is None:
            size, default = 0, False
        elif type(blocklist) is SentinelBlocklist:
            size = len(blocklist._blocked)
            default = blocklist._blocked == DEFAULT_BLOCKLIST._blocked
        else:
            size, default = None, False
        return ResolverSettings(
            routing_mode=options.routing_mode,
            max_query_length=options.max_query_length,
            default_timeout=options.default_timeout,
            default_to=options.default_to,
            on_missing=options.on_missing,
            normalizer=normalizer._profile
            if type(normalizer) is TextNormalizer
            else type(normalizer).__name__,
            blocklist_size=size,
            default_blocklist=default,
        )

    @property
    def profile(self) -> ResolverProfile:
        """Show matching behaviour and settings without loading more indexes."""
        if self._profile is None:
            raise ValueError("An injected runner has no compiled profile")
        return self._profile

    def snapshot(self) -> "Snapshot":
        """Retain a verified copy that can reopen after this resolver closes.

        Capture can use local disk space. Call close() on the snapshot or
        use it as a context manager to release its private files.
        """
        from resolvekit.core.catalogue import Snapshot

        return Snapshot.capture(self)

    def fingerprint(self) -> str:
        """Verify and identify the effective catalogue, policies and implementation.

        This may read catalogue files. A fingerprint identifies data without
        retaining a copy, and raises FingerprintError for unverifiable inputs. A
        custom matcher is one of those unless it has a ``version``, because its
        function cannot be inspected.
        """
        from resolvekit.core.catalogue import fingerprint

        return fingerprint(self)

    def variant(self, *, capabilities: Sequence[Capability]) -> "Resolver":
        """Open an independent resolver on the same ordered catalogue.

        The sequence replaces the current selection. Use
        ``[*resolver.capabilities, extra]`` to keep the current declarations.
        Close the returned resolver explicitly or use it as a context manager.
        """
        with Operation(self), self._reserve_files():
            if not self._selection.bases or self._compiled is None:
                raise ValueError("A variant requires a resolver loaded from data")
            options = replace(
                self._open_options(),
                capabilities=freeze_capabilities(capabilities),
            )
            return self._reopen(self._selection, options)

    @classmethod
    def from_bundle(
        cls,
        path: str | Path,
        *,
        strict: bool = False,
        matchers: Sequence[Matcher] = (),
    ) -> "Resolver":
        """Open an exported, verified catalogue locally without discovery.

        Args:
            path: Directory written by ``Snapshot.export()``.
            strict: Refuse a bundle exported from a different runtime. By
                default, a ``UserWarning`` lists what differs: Python, SQLite,
                dependency or package versions, or code the bundle uses.
            matchers: The custom matchers of the exported resolver, because a
                bundle does not hold their functions.

        Raises:
            ValueError: If ``matchers`` does not name the bundle's matchers, or
                one differs from the exported one in a field.
            BundleError: If the data files differ from those exported, the bundle
                is otherwise invalid, or ``strict`` is set and the runtime differs.
        """
        from resolvekit.core.catalogue import open_bundle

        return open_bundle(cls, path, strict=strict, matchers=matchers)

    @overload
    @classmethod
    def from_spec(
        cls,
        spec: ResolverSpec | Mapping[str, object],
        *,
        inputs: Mapping[str, object] | None = None,
        matchers: Sequence[Matcher] = (),
        trace: bool | TraceSink | None = None,
        normalizer: TextNormalizer | None = None,
        sqlite_tuning: SQLiteTuning | None = None,
        sentinel_blocklist: SentinelBlocklist | None | _Unset = UNSET,
        return_report: Literal[False] = False,
    ) -> "Resolver": ...

    @overload
    @classmethod
    def from_spec(
        cls,
        spec: ResolverSpec | Mapping[str, object],
        *,
        inputs: Mapping[str, object] | None = None,
        matchers: Sequence[Matcher] = (),
        trace: bool | TraceSink | None = None,
        normalizer: TextNormalizer | None = None,
        sqlite_tuning: SQLiteTuning | None = None,
        sentinel_blocklist: SentinelBlocklist | None | _Unset = UNSET,
        return_report: Literal[True],
    ) -> "dict[str, AugmentResult]": ...

    @classmethod
    def from_spec(
        cls,
        spec: ResolverSpec | Mapping[str, object],
        *,
        inputs: Mapping[str, object] | None = None,
        matchers: Sequence[Matcher] = (),
        trace: bool | TraceSink | None = None,
        normalizer: TextNormalizer | None = None,
        sqlite_tuning: SQLiteTuning | None = None,
        sentinel_blocklist: SentinelBlocklist | None | _Unset = UNSET,
        return_report: bool = False,
    ) -> "Resolver | dict[str, AugmentResult]":
        """Open a resolver from validated configuration or a mapping.

        ``inputs`` supplies named tables for a record source or ordered overlays.
        ``matchers`` supplies the custom matchers that the recipe names, because a
        recipe does not hold their functions.
        ``trace`` and ``sentinel_blocklist`` override the spec's settings when
        supplied. ``sentinel_blocklist=None`` disables the blocklist. Pass a custom
        ``normalizer`` or ``sqlite_tuning`` here, because a recipe holds neither.
        The returned resolver owns its stores and supports context management.

        ``return_report=True`` returns an :class:`AugmentResult` for each overlay,
        by input name. All of them hold the same opened resolver.

        Warns:
            UserWarning: If a record table has no ID column, or if no row of an
                overlay table was linked or added.

        Raises:
            ValueError: If ``return_report`` is set and the recipe has no overlays.
            ValueError: If ``matchers`` does not name the recipe's matchers, or one
                differs from the saved one in a field.
            ValueError: If the recipe has overlays and this class overrides the
                base constructor, ``from_modules``, ``from_datapacks``,
                ``augment`` or ``store_for_domain``. Open the base and call
                ``augment()`` for each layer instead.
        """
        spec = ResolverSpec.model_validate(spec)
        if return_report and not spec.overlays:
            raise ValueError("return_report=True requires a recipe with overlays")
        options = OpenOptions(
            routing_mode=spec.routing_mode,
            trace=spec.trace if trace is None else trace,
            normalizer=normalizer,
            max_query_length=spec.max_query_length,
            cache_size=spec.cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=spec.default_timeout,
            sentinel_blocklist=spec.sentinel_blocklist
            if isinstance(sentinel_blocklist, _Unset)
            else sentinel_blocklist,
            default_to=spec.default_to,
            on_missing=spec.on_missing,
            warm=spec.warm,
            capabilities=restore_matchers(
                spec.capabilities, matchers_by_name(matchers)
            ),
        )

        def open_base(load_options: _ResolverLoadOptions) -> Resolver:
            domains = list(spec.domains) if spec.domains is not None else None
            module_ids = list(spec.module_ids) if spec.module_ids is not None else None
            match spec.source:
                case "auto":
                    return cls.auto(domains=domains, **load_options)
                case "lite":
                    return cls.lite(module_ids=module_ids, **load_options)
                case "modules":
                    return cls.from_modules(
                        module_ids=module_ids, domains=domains, **load_options
                    )
                case "datapacks":
                    assert spec.datapack_paths is not None
                    return cls.from_datapacks(
                        datapack_paths=list(spec.datapack_paths),
                        domains=domains,
                        **load_options,
                    )
                case "records":
                    raise ValueError("A record source requires named inputs")

        if spec.records is None and not spec.overlays and inputs is None:
            return open_base(options.factory_kwargs())
        from resolvekit.core.api._spec_inputs import open_with_inputs
        from resolvekit.core.byod.result import overlay_report

        resolver, outcomes = open_with_inputs(cls, spec, inputs, options, open_base)
        if not return_report:
            return resolver
        return {
            name: overlay_report(resolver, outcome)
            for name, outcome in outcomes.items()
        }

    @classmethod
    @_refuse_confidence_threshold(f"use {THRESHOLD_REPLACEMENT}")
    def from_datapacks(
        cls,
        *,
        datapack_paths: list[str | Path],
        domains: list[str] | None = None,
        routing_mode: RoutingMode = RoutingMode.AUTO,
        trace: bool | TraceSink = False,
        normalizer: TextNormalizer | None = None,
        max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
        cache_size: int = DEFAULT_CACHE_SIZE,
        sqlite_tuning: SQLiteTuning | None = None,
        default_timeout: float | None = None,
        capabilities: Sequence[Capability] | _Unset = UNSET,
        sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
        default_to: str | list[str] | None = None,
        on_missing: "Literal['raise','null','auto']" = "auto",
        warm: bool = True,
    ) -> "Resolver":
        """Create resolver from one or more explicit datapack filesystem paths.

        Args:
            datapack_paths: Paths to DataPack directories (with metadata.json).
            domains: Which domain packs to enable (default: all in datapacks).
            routing_mode: How to route queries (see ``Resolver.__init__`` for full docs).
            trace: Whether to collect trace events. Pass True for an in-memory
                sink, or a TraceSink instance to use directly.
            normalizer: Custom text normalizer (see ``Resolver.__init__`` for full docs).
            max_query_length: Maximum query length before truncation (see
                ``Resolver.__init__`` for full docs).
            cache_size: LRU result cache size (see ``Resolver.__init__`` for full docs).
            sqlite_tuning: SQLite connection tuning parameters (see
                ``Resolver.__init__`` for full docs).
            default_timeout: Default per-call timeout in seconds (see
                ``Resolver.__init__`` for full docs).
            capabilities: Complete matching and decision selection. Omit for pack defaults.
            sentinel_blocklist: Placeholder/junk blocklist (see
                ``Resolver.__init__`` for full docs).
            default_to: Default output code system or name variant (see
                ``Resolver.__init__`` for full docs).
            on_missing: Miss policy for the default output chain (see
                ``Resolver.__init__`` for full docs).
            warm: Start a background index warm-up on construction (see
                ``Resolver.__init__`` for full docs).

        Returns:
            Configured Resolver instance
        """
        return _build_resolver_from_paths(
            cls=cls,
            datapack_paths=datapack_paths,
            packs=domains,
            routing_mode=routing_mode,
            trace=trace,
            normalizer=normalizer,
            max_query_length=max_query_length,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            **_matching_options(capabilities),
            sentinel_blocklist=sentinel_blocklist,
            default_to=default_to,
            on_missing=on_missing,
            warm=warm,
        )

    @classmethod
    @_refuse_confidence_threshold(f"use {THRESHOLD_REPLACEMENT}")
    def from_modules(
        cls,
        *,
        module_ids: list[str] | None = None,
        domains: list[str] | None = None,
        routing_mode: RoutingMode = RoutingMode.AUTO,
        trace: bool | TraceSink = False,
        normalizer: TextNormalizer | None = None,
        max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
        cache_size: int = DEFAULT_CACHE_SIZE,
        sqlite_tuning: SQLiteTuning | None = None,
        default_timeout: float | None = None,
        capabilities: Sequence[Capability] | _Unset = UNSET,
        sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
        default_to: str | list[str] | None = None,
        on_missing: "Literal['raise','null','auto']" = "auto",
        warm: bool = True,
    ) -> "Resolver":
        """Create resolver from installed or explicitly registered modules.

        Args:
            module_ids: Specific module IDs to load (e.g. ``["geo.countries"]``).
                Authoritative: the load set is exactly these modules. Declared
                ``module_dependencies`` are advisory cross-references and are
                NOT auto-loaded — name every module you want (e.g.
                ``["geo.cities", "geo.countries"]`` for city resolution backed
                by country context). The load set therefore depends only on this
                argument, never on which packs happen to be cached or shipped,
                so resolution is identical on a dev box and a lean deployment.
                Bundled modules load in manifest order, then third-party modules
                in module ID order, regardless of the order given.
                Overlay base modules are the one exception (an overlay is not a
                standalone dataset, so its base is always pulled in). Pass
                ``None`` to load the same modules as ``auto()``.
            domains: Which domain packs to enable (default: all in modules).
            routing_mode: How to route queries (see ``Resolver.__init__`` for full docs).
            trace: Whether to collect trace events.
            normalizer: Custom text normalizer (see ``Resolver.__init__`` for full docs).
            max_query_length: Maximum query length before truncation (see
                ``Resolver.__init__`` for full docs).
            cache_size: LRU result cache size (see ``Resolver.__init__`` for full docs).
            sqlite_tuning: SQLite connection tuning parameters (see
                ``Resolver.__init__`` for full docs).
            default_timeout: Default per-call timeout in seconds (see
                ``Resolver.__init__`` for full docs).
            capabilities: Complete matching and decision selection. Omit for pack defaults.
            sentinel_blocklist: Placeholder/junk blocklist (see
                ``Resolver.__init__`` for full docs).
            default_to: Default output code system or name variant (see
                ``Resolver.__init__`` for full docs).
            on_missing: Miss policy for the default output chain (see
                ``Resolver.__init__`` for full docs).
            warm: Start a background index warm-up on construction (see
                ``Resolver.__init__`` for full docs).

        Returns:
            Configured Resolver instance
        """
        matching = _matching_options(capabilities)
        if isinstance(default_to, list):
            default_to = default_to.copy()
        module_paths = _resolve_requested_module_paths(module_ids)
        return _build_resolver_from_paths(
            cls=cls,
            datapack_paths=list(module_paths.values()),
            packs=domains,
            routing_mode=routing_mode,
            trace=trace,
            normalizer=normalizer,
            max_query_length=max_query_length,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            **matching,
            sentinel_blocklist=sentinel_blocklist,
            default_to=default_to,
            on_missing=on_missing,
            warm=warm,
        )

    @classmethod
    @_refuse_confidence_threshold(f"use {THRESHOLD_REPLACEMENT}")
    def auto(
        cls,
        *,
        domains: list[str] | None = None,
        routing_mode: RoutingMode = RoutingMode.AUTO,
        trace: bool | TraceSink = False,
        normalizer: TextNormalizer | None = None,
        max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
        cache_size: int = DEFAULT_CACHE_SIZE,
        sqlite_tuning: SQLiteTuning | None = None,
        default_timeout: float | None = None,
        capabilities: Sequence[Capability] | _Unset = UNSET,
        sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
        default_to: str | list[str] | None = None,
        on_missing: "Literal['raise','null','auto']" = "auto",
        warm: bool = True,
    ) -> "Resolver":
        """Create a resolver from the installed modules that ship with their data.

        This includes modules of other packages. Downloaded modules are left out,
        so two machines with the same packages give the same answers. To load one,
        name it: ``Resolver.from_modules(module_ids=["geo.countries",
        "geo.cities"])``. ``org.channels`` also loads only by name.
        Optionally filter by domain pack ID.

        Args:
            domains: If given, only include modules whose domain_pack_id
                is in this list.
            routing_mode: How to route queries (see ``Resolver.__init__`` for full docs).
            trace: Whether to collect trace events. Pass True for an in-memory
                sink, or a TraceSink instance to use directly.
            normalizer: Custom text normalizer (see ``Resolver.__init__`` for full docs).
            max_query_length: Maximum query length before truncation (see
                ``Resolver.__init__`` for full docs).
            cache_size: LRU result cache size (see ``Resolver.__init__`` for full docs).
            sqlite_tuning: SQLite connection tuning parameters (see
                ``Resolver.__init__`` for full docs).
            default_timeout: Default per-call timeout in seconds (see
                ``Resolver.__init__`` for full docs).
            capabilities: Complete matching and decision selection. Omit for pack defaults.
            sentinel_blocklist: Placeholder/junk blocklist (see
                ``Resolver.__init__`` for full docs).
            default_to: Default output code system or name variant (see
                ``Resolver.__init__`` for full docs).
            on_missing: Miss policy for the default output chain (see
                ``Resolver.__init__`` for full docs).
            warm: Start a background index warm-up on construction (see
                ``Resolver.__init__`` for full docs).

        Returns:
            Configured Resolver instance
        """
        options = _ResolverLoadOptions(
            routing_mode=routing_mode,
            trace=trace,
            normalizer=normalizer,
            max_query_length=max_query_length,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            **_matching_options(capabilities),
            sentinel_blocklist=sentinel_blocklist,
            default_to=default_to.copy()
            if isinstance(default_to, list)
            else default_to,
            on_missing=on_missing,
            warm=warm,
        )

        if domains is not None:
            from resolvekit.core.api.loading.module_catalog import _auto_domain_paths

            return cls.from_datapacks(
                datapack_paths=_auto_domain_paths(domains), **options
            )
        return cls.from_modules(**options)

    # -- Country-level geo module IDs for the lite preset --
    # Deliberately excludes geo.admin1 and the deeper admin / cities tiers to
    # keep cold-start time and resident memory small. Selection is authoritative,
    # so the load set is exactly these IDs — naming a tier loads only that tier.
    # To add admin-1 coverage, pass module_ids=["geo.countries", "geo.admin1"].
    _LITE_GEO_MODULE_IDS: tuple[str, ...] = (
        "geo.countries",
        "geo.regions",
        "geo.continents",
        "geo.continental_unions",
    )

    @classmethod
    @_refuse_confidence_threshold(f"use {THRESHOLD_REPLACEMENT}")
    def lite(
        cls,
        *,
        module_ids: list[str] | None = None,
        routing_mode: RoutingMode = RoutingMode.AUTO,
        trace: bool | TraceSink = False,
        normalizer: TextNormalizer | None = None,
        max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
        cache_size: int = DEFAULT_CACHE_SIZE,
        sqlite_tuning: SQLiteTuning | None = None,
        default_timeout: float | None = None,
        capabilities: Sequence[Capability] | _Unset = UNSET,
        sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
        default_to: str | list[str] | None = None,
        on_missing: "Literal['raise','null','auto']" = "auto",
        warm: bool = True,
    ) -> "Resolver":
        """Create a footprint-optimised resolver from a curated small module set.

        Loads only country-level geo modules by default
        (``geo.countries``, ``geo.regions``, ``geo.continents``,
        ``geo.continental_unions``).  This skips the large admin and cities
        dictionaries, reducing cold-start time and RSS compared with
        :meth:`auto`.

        The SymSpell index for these modules is still built **lazily** on the
        first fuzzy query — the common exact-name / code resolution path has
        essentially zero extra cost.

        Callers that need a custom module set can pass *module_ids* explicitly;
        passing ``None`` (the default) uses the built-in lite selection.

        Note: ``auto()`` remains the default and covers all the modules that
        ship with their data.  Use ``lite()`` when startup latency or resident
        memory is the primary constraint and country-level resolution suffices.

        To add admin-1 coverage at higher memory cost::

            resolver = Resolver.lite(module_ids=["geo.countries", "geo.admin1"])

        Args:
            module_ids: Override the lite module set.  Pass a list of module
                IDs (e.g. ``["geo.countries"]``) or ``None`` to use the
                built-in lite selection.
            routing_mode: How to route queries (see ``Resolver.__init__`` for full docs).
            trace: Whether to collect trace events.
            normalizer: Custom text normalizer (see ``Resolver.__init__`` for full docs).
            max_query_length: Maximum query length before truncation (see
                ``Resolver.__init__`` for full docs).
            cache_size: LRU result cache size (see ``Resolver.__init__`` for full docs).
            sqlite_tuning: SQLite connection tuning parameters (see
                ``Resolver.__init__`` for full docs).
            default_timeout: Default per-call timeout in seconds (see
                ``Resolver.__init__`` for full docs).
            capabilities: Complete matching and decision selection. Omit for pack defaults.
            sentinel_blocklist: Placeholder/junk blocklist (see
                ``Resolver.__init__`` for full docs).
            default_to: Default output code system or name variant (see
                ``Resolver.__init__`` for full docs).
            on_missing: Miss policy for the default output chain (see
                ``Resolver.__init__`` for full docs).
            warm: Start a background index warm-up on construction (see
                ``Resolver.__init__`` for full docs).

        Returns:
            Configured Resolver instance
        """
        matching = _matching_options(capabilities)
        if isinstance(default_to, list):
            default_to = default_to.copy()
        ids = (
            list(module_ids)
            if module_ids is not None
            else list(cls._LITE_GEO_MODULE_IDS)
        )
        return cls.from_modules(
            module_ids=ids,
            routing_mode=routing_mode,
            trace=trace,
            normalizer=normalizer,
            max_query_length=max_query_length,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            **matching,
            sentinel_blocklist=sentinel_blocklist,
            default_to=default_to,
            on_missing=on_missing,
            warm=warm,
        )

    def entity(
        self,
        text_or_id: str | None = None,
        *,
        alpha_2: str | None = None,
        alpha_3: str | None = None,
        numeric: str | None = None,
        iso2: str | None = None,
        iso3: str | None = None,
        dcid: str | None = None,
        domain: str | list[str] | None = None,
        **code_kwargs: str,
    ) -> EntityRecord | None:
        """Look up a fully hydrated entity by text, ID, or code.

        Pass ``text_or_id`` or one code-system kwarg, not both.

        Resolution order:
        1. If any code-system kwarg is set (``alpha_2``, ``iso2``, etc.),
           look up via that code system.
        2. Else if ``text_or_id`` looks like an entity ID
           (e.g. ``"country/USA"``), look up that exact ID.
        3. Else resolve ``text_or_id`` as free text and return the entity.

        Ambiguous matches raise :class:`AmbiguousResolutionError` from every
        path (code-lookup and free-text alike) — there's no silent path that
        masks ambiguity behind ``None``.

        Args:
            text_or_id: Entity text or ID (e.g. ``"United States"`` or
                ``"country/USA"``).  Positional-or-keyword (no ``/`` marker).
            alpha_2: ISO 3166-1 alpha-2 code (pycountry-compat alias for
                ``iso2``).
            alpha_3: ISO 3166-1 alpha-3 code (pycountry-compat alias for
                ``iso3``).
            numeric: ISO 3166-1 numeric code.
            iso2: ISO 3166-1 alpha-2 code (alias for ``alpha_2``).
            iso3: ISO 3166-1 alpha-3 code (alias for ``alpha_3``).
            dcid: Data Commons ID.
            domain: Optional domain filter. A record from another domain is not
                returned.
            **code_kwargs: Any other code system by name (e.g.
                ``wikidata="Q30"``).

        Returns:
            EntityRecord if found, None otherwise.

        Raises:
            ValueError: If more than one code-system kwarg is provided, or
                both ``text_or_id`` and a code-system kwarg.
            UnknownCodeSystemError: If no loaded pack has the code system of
                the kwarg. A code that matches nothing returns ``None``.
            UnknownDomainError: If ``domain`` names a domain that is not loaded.
            AmbiguousResolutionError: If the lookup matches multiple entities.
            ResolutionError: If the lookup of a free text failed, for example
                because a custom matcher raised an error.
            RuntimeError: If the resolver has been closed.
        """
        with Operation(self):
            from resolvekit.core.api.entities.lookup import _entity_dispatch

            return _entity_dispatch(
                resolver=self,
                text_or_id=text_or_id,
                alpha_2=alpha_2,
                alpha_3=alpha_3,
                numeric=numeric,
                iso2=iso2,
                iso3=iso3,
                dcid=dcid,
                domain=domain,
                code_kwargs=code_kwargs,
            )

    # Non-scalar KNOWN_PIVOTS that return a list rather than a scalar string;
    # related(to=) must reject these to keep the list[str | None] annotation honest.
    _NON_SCALAR_PIVOTS: frozenset[str] = frozenset({"aliases"})

    def _resolve_entity_arg(self, entity_or_id: "str | EntityRecord") -> EntityRecord:
        """Resolve the source of a relation by exact ID or name."""
        return resolve_exact_reference(
            entity_or_id, runner=self._runner, normalize=self._name_key
        )

    def _name_key(self, text: str, pack_id: str) -> str:
        """Return the key *pack_id* stores for the name *text*."""
        return self._normalize(text, pack_id).normalized

    def related(
        self,
        entity_or_id: "str | EntityRecord",
        *,
        relation: str | None = None,
        as_of: date | str | None = None,
        to: str | None = None,
    ) -> "list[EntityRecord] | list[str | None]":
        """Return resolved related entities for *entity_or_id*, deduped, in edge order.

        Resolves the input deterministically (EntityRecord used directly; a
        string is matched by exact entity ID then exact name/alias — never
        fuzzy). Names ignore case and follow each pack's normalization. For each
        relation edge (optionally filtered by *relation* and *as_of*), looks up
        the target via exact entity-ID lookup; unresolvable targets are
        omitted. With *to* set, each resolved entity is pivoted via
        ``EntityRecord.to(to)`` and the method returns those code/attribute
        values instead.

        Unlike ``entity()``, this method is deterministic-only and never falls
        back to fuzzy resolution. Unlike ``group()``, ``as_of=None``
        returns all edges regardless of date (not today's default).

        Args:
            entity_or_id: An EntityRecord, an entity ID string (e.g.
                ``"country/FRA"`` or ``"AfricanDevelopmentBank"``), or an exact
                canonical name/alias string (e.g. ``"France"``).
            relation: When given, only follow edges of this type (e.g.
                ``"contained_in"``).  ``None`` follows all edge types.
            as_of: When given, only edges whose validity window includes this
                date are considered (half-open ``[valid_from, valid_until)``).
                ``None`` returns all edges regardless of date.  Accepts a
                ``datetime.date`` or an ISO-8601 string (``"2020-01-01"``).
            to: When given, pivot each resolved entity via
                ``EntityRecord.to(to)`` and return code/attribute strings
                instead of EntityRecord objects.  Must be a scalar code system
                or attribute (e.g. ``"iso3"``); raises ``UnknownCodeSystemError``
                for unknown or non-scalar pivots (e.g. ``"aliases"``).

        Returns:
            ``list[EntityRecord]`` when *to* is ``None``;
            ``list[str | None]`` when *to* is set.

        Raises:
            EntityNotFoundError: String *entity_or_id* matches no entity.
            AmbiguousResolutionError: String *entity_or_id* matches >1 entity.
            UnknownCodeSystemError: *to* is unknown or non-scalar.
            RuntimeError: Resolver is closed.
        """

        with Operation(self):
            # Validate to= as a scalar pivot before doing any work.
            if to is not None:
                scalar_pivots = KNOWN_PIVOTS - self._NON_SCALAR_PIVOTS
                if to in self._NON_SCALAR_PIVOTS:
                    available = sorted(
                        self._runner.available_code_systems | scalar_pivots
                    )
                    raise UnknownCodeSystemError(
                        to,
                        available,
                        hint=f"{to!r} returns a list, not a scalar; available scalars: {available}",
                    )
                # name / name:<lang|kind>[:<script>] tokens are always scalar (str | None).
                # parse_name_grammar validates the grammar and raises UnknownOutputError
                # on malformed tokens — let that propagate as-is.
                _is_name_token = to == "name" or to.startswith("name:")
                if _is_name_token:
                    parse_name_grammar(to)  # raises UnknownOutputError on bad grammar
                elif (
                    to not in scalar_pivots
                    and to not in self._runner.available_code_systems
                ):
                    available = sorted(
                        self._runner.available_code_systems | scalar_pivots
                    )
                    raise UnknownCodeSystemError(to, available)

            entity = self._resolve_entity_arg(entity_or_id)

            as_of_date = coerce_as_of(as_of)
            records = related_entities(
                entity, runner=self._runner, relation=relation, as_of=as_of_date
            )
            if to is None:
                return records

            return pivot_entities(records, to)

    _GEO_HIERARCHY_TYPES: frozenset[str] = HIERARCHY_TYPES

    def _resolve_container(self, container: "str | EntityRecord") -> EntityRecord:
        """Resolve a container by exact reference. See ``select_container``."""
        if isinstance(container, EntityRecord):
            return container
        return resolve_exact_reference(
            container,
            runner=self._runner,
            normalize=self._name_key,
            select_owner=lambda owners: select_container(
                owners,
                hierarchy_types=self._GEO_HIERARCHY_TYPES,
                own=self._group_finder.own_records(container),
            ),
        )

    def within(
        self,
        container: "str | EntityRecord | Group",
        *,
        entity_type: str | list[str] | None = None,
        recursive: bool = True,
        max_depth: int | None = None,
        as_of: date | str | None = None,
        to: str | None = None,
    ) -> "list[EntityRecord] | list[str | None]":
        """Return entities geographically contained in *container*, recursively.

        Reverse-walks ``contained_in`` edges from the resolved container with a
        visited-set (the geographic graph is a DAG: Americas ⊃ South America).
        Results are deduped and sorted by ``entity_id`` (so minted regions sort in
        numeric ``m49/*`` order, NOT geographic order).

        As in ``group()``, ``as_of=None`` means today: dissolved states such
        as Czechoslovakia (CSK) are left out unless a past ``as_of`` is given.
        ``entity_type`` filters the OUTPUT only. Intermediate
        regions are still traversed to reach their descendants. ``recursive=False``
        is equivalent to ``max_depth=1`` (direct children only). With ``to`` set,
        each result is pivoted via ``EntityRecord.to(to)`` to a scalar code, the
        same pivot ``related()`` uses.
        Entities lacking the code yield ``None`` holes, so pair it with
        ``entity_type`` to keep the rows aligned.

        When a name matches both a canonical geographic hierarchy node and another
        entity (e.g. a same-named statistical aggregate), within() prefers the
        geographic hierarchy node, whose ``entity_type`` is ``"geo.subregion"``
        (UN M.49 sub-regions such as Western Europe or Sub-Saharan Africa) or
        ``"geo.continent"``.  Ambiguous non-geographic cases raise
        ``AmbiguousResolutionError``.  The same preference applies to an entity ID
        that several domains hold.

        A group whose list does not allow every use gives a ``GroupTermsWarning`` that
        names the terms, once for each call, also for a ``Group`` that is already open.
        A name that stands for a place in the packs uses no list and gives none.

        **entity_type filter and statistical aggregates:**
        ``entity_type="geo.region"`` returns *statistical* aggregates (LDCs, SIDS,
        development groups).  For UN M.49 geographic sub-regions use
        ``entity_type="geo.subregion"``.  Example:
        ``within("Africa", entity_type="geo.subregion")`` returns the six African
        M.49 sub-regions (Western/Eastern/Northern/Middle/Southern Africa,
        Sub-Saharan Africa); ``entity_type="geo.region"`` would return any same-named
        statistical aggregates instead.  To fetch a specific sub-region node (e.g.
        Western Europe / ``m49/155``) use ``entity("Western Europe")``, because
        ``within`` returns only the descendants of the container.

        Args:
            container: Region name, alias, or entity ID (e.g. "Africa",
                "Eastern Africa", "wikidataId/Q15"). Matched by exact ID, then
                by exact name or alias, without fuzzy matching. A group,
                published or from your own data, contains its members, the
                entities with a ``contained_in`` link to it, and the places
                inside both. Give its ID, its name or a ``Group``. The name of
                a region that publishers define means the group that
                ``group()`` opens: "North America" has 41 countries, and its
                record ``wikidataId/Q49`` has the 5 of Northern America. If the
                record has all members of the group, as for "Africa", the
                record is used. It goes back further than the list, and can
                have places that the list leaves out, such as Kosovo in
                Europe. A name in your own data means your record, before any
                of these, if a ``contained_in`` or ``member_of`` link in your
                data points to it. The name of a country means the country. An
                area that a ``contained_in`` link puts a group in does not
                contain the group's members.
            entity_type: Restrict OUTPUT to these types (e.g. ``"geo.country"``,
                ``"geo.subregion"`` for UN M.49 sub-regions, ``"geo.region"`` for
                statistical aggregates). Intermediate regions are traversed
                regardless. A territory is within its sovereign's country but
                does not inherit that country's regions, unions or statistical
                groups. ``within("EU", entity_type="geo.country")`` returns the
                27 member states.
                Accepts a single string or a list of strings.
            recursive: Walk transitively (default). False ⇒ direct children only.
            max_depth: Bound the descent in hops (1 = direct children). None =
                unbounded.
            as_of: Half-open [valid_from, valid_until) filter. Defaults to
                today. Accepts a ``datetime.date`` or an ISO-8601 string
                (``"2020-01-01"``). The members of a group are those on this
                date. A ``Group`` keeps its own date when this is None.
            to: Scalar pivot (e.g. "iso3"); returns code strings (None where
                absent) instead of EntityRecords.

        Returns:
            ``list[EntityRecord]`` when *to* is None; ``list[str | None]`` when
            *to* is set.

        Raises:
            EntityNotFoundError: *container* matches no entity.
            AmbiguousResolutionError: *container* matches multiple non-geographic
                entities, or multiple canonical geographic nodes.
            AmbiguousGroupError: *container* is a name that several groups have,
                and no place with this name has any of their members.
            GroupCoverageError: *container* is a group whose list does not go
                back to *as_of*.
            UnknownCodeSystemError: *to* is unknown or non-scalar.
            RuntimeError: Resolver is closed.

        Examples:
            >>> r.within("Africa", entity_type="geo.country", to="iso3")   # ~54 ISO3
            >>> r.within("Europe", entity_type="geo.country")              # EntityRecords
            >>> r.within("Eastern Africa", entity_type="geo.country", to="iso3")
            >>> r.within(r.group("Africa", source="OECD"), to="name")
        """

        with Operation(self):
            # Validate to= as a scalar pivot before doing any work.
            if to is not None:
                validate_scalar_pivot(
                    to, available_code_systems=self._runner.available_code_systems
                )

            as_of = coerce_as_of(as_of)
            start = self._group_finder.containment_start(container, as_of)

            # Normalize entity_type to frozenset for the collaborator.
            entity_type_set: frozenset[str] | None = None
            if entity_type is not None:
                if isinstance(entity_type, str):
                    entity_type_set = frozenset({entity_type})
                else:
                    entity_type_set = frozenset(entity_type)

            if not recursive:
                max_depth = 1 if max_depth is None else min(max_depth, 1)
            entity_ids = self._containment_api.contained_ids(
                start.nodes,
                members=start.members,
                entity_type=entity_type_set,
                max_depth=max_depth,
                as_of=start.as_of,
                exclude_nested_countries=not any(
                    counts_country_links(node.entity_type) for node in start.nodes
                ),
            )
            values: list[EntityRecord] | list[str | None]
            if to is not None:
                values = output_values(entity_ids, to, runner=self._runner)
            else:
                records = self._runner.bulk_get_entities(entity_ids)
                values = [records[eid] for eid in entity_ids if eid in records]
            if (
                start.members
                and not values
                and not self._runner.entity_types_by_id(set(start.members))
            ):
                warn_caller("within: no loaded module has a member of this group")
            return values

    def _validate_lookup_options(
        self, domain: str | list[str] | None, from_system: str | None
    ) -> frozenset[str] | None:
        if domain is None and from_system is None:
            return None
        domains = _normalize_domain(domain)
        self._query_preparer.validate_domains(domains)
        self._code_lookup.validate_system(from_system)
        return domains

    def _lookup_timeout(self, timeout: float | None) -> float | None:
        effective = (
            check_timeout(timeout) if timeout is not None else self._default_timeout
        )
        # Budgets below one nanosecond have already elapsed by the time
        # a query can run. Coarse clocks may otherwise report the same tick.
        if effective is not None and effective < 1e-9:
            return 0.0
        return effective

    def _deadline(self, timeout: float | None) -> float | None:
        budget = self._lookup_timeout(timeout)
        return time.monotonic() + budget if budget is not None else None

    def _sentinel_result(self, text: str) -> ResolutionResult | None:
        if self._sentinel_blocklist is not None and self._sentinel_blocklist.is_blocked(
            text
        ):
            return ResolutionResult(
                status=ResolutionStatus.NO_MATCH,
                reasons=(ReasonCode.SENTINEL_BLOCKED,),
                query_text=text,
            )
        return None

    def _resolve_input(
        self,
        text: object,
        *,
        domain: str | list[str] | None,
        context: ResolutionContext | dict[str, Any] | None,
        from_system: str | None,
        include_entity: bool,
        timeout: float | None,
        on_context: Callable[[ResolutionContext], None] | None = None,
        id_only: bool = False,
        on_detailed: Callable[[Query, PipelineResult], None] | None = None,
        trace_sink: TraceSink | None = None,
        policy: MatchPolicy | None = None,
        matcher_answers: "RowAnswers | None" = None,
        matcher_call: "MatcherCall | None" = None,
    ) -> ResolutionResult:
        with Operation(self):
            domains = self._validate_lookup_options(domain, from_system)
            # result.explain() replays with an infinite budget, which also
            # overrides the default timeout. Other calls need a finite one.
            effective_timeout = (
                None
                if trace_sink is not None and timeout == math.inf
                else self._lookup_timeout(timeout)
            )
            deadline = (
                time.monotonic() + effective_timeout
                if effective_timeout is not None
                else None
            )
            try:
                value = coerce_lookup_input(text)
                reason = (
                    ReasonCode.INVALID_INPUT_TYPE
                    if text is None
                    else ReasonCode.INVALID_QUERY
                )
            except TypeError:
                if on_detailed is None:
                    raise
                value = None
                reason = ReasonCode.INVALID_INPUT_TYPE
            if value is None:
                return self._invalid_query_result(reason)._bind_explanation(
                    weakref.ref(self), source="invalid_input"
                )
            try:
                typed_context = coerce_context(
                    context, resolver=self, deadline=deadline
                )
                check_deadline(deadline)
            except TimeoutError:
                result = _TIMEOUT_RESULT.model_copy(update={"query_text": value})
                return result._bind_explanation(weakref.ref(self), source="timeout")
            if on_context is not None:
                on_context(self._query_preparer.effective_context(typed_context))
            if from_system is not None or self._sentinel_result(value) is None:
                checked = self._warn_unmatchable_context(
                    typed_context, value, deadline=deadline
                )
                if checked and typed_context and typed_context.parent_ids:
                    self._warn_parent_terms(typed_context.parent_ids)
            options: dict[str, Any] = {}
            if from_system is not None:
                options["from_system"] = from_system
            if deadline is not None:
                options["deadline"] = deadline
            if id_only:
                options["id_only"] = True
            if on_detailed is not None:
                options["on_detailed"] = on_detailed
                options["trace_sink"] = trace_sink
            if policy is not None:
                options["policy"] = policy
            if matcher_answers is not None:
                options["matcher_answers"] = matcher_answers
            if matcher_call is not None:
                options["matcher_call"] = matcher_call
            return self._resolve_inner(
                value,
                normalized_domain=domains,
                context=typed_context,
                include_entity=include_entity,
                timeout=effective_timeout,
                **options,
            )

    def _resolve_inner(
        self,
        text: str,
        *,
        normalized_domain: frozenset[str] | None,
        context: ResolutionContext | None,
        include_entity: bool,
        timeout: float | None,
        _self_ref: "weakref.ref[Explainer] | None" = None,
        from_system: str | None = None,
        records: dict[tuple[str | None, str], EntityRecord | None] | None = None,
        id_only: bool = False,
        deadline: float | None = None,
        on_detailed: Callable[[Query, PipelineResult], None] | None = None,
        trace_sink: TraceSink | None = None,
        policy: MatchPolicy | None = None,
        use_matchers: bool = True,
        matcher_answers: "RowAnswers | None" = None,
        matcher_call: "MatcherCall | None" = None,
        built: ResolutionResult | None = None,
    ) -> ResolutionResult:
        """Execute one validated row and bind provenance to the returned decision."""
        ref = (
            _self_ref if _self_ref is not None else weakref.ref(cast("Explainer", self))
        )
        if not isinstance(text, str):
            return (
                self._invalid_query_result(ReasonCode.INVALID_INPUT_TYPE)
                .model_copy()
                ._bind_explanation(ref, source="invalid_input")
            )
        if deadline is None and timeout is not None:
            deadline = time.monotonic() + timeout
        try:
            check_deadline(deadline)
        except TimeoutError:
            return _TIMEOUT_RESULT.model_copy(
                update={"query_text": text}
            )._bind_explanation(ref, source="timeout")
        if not text.strip():
            return (
                self._invalid_query_result()
                .model_copy(update={"query_text": text})
                ._bind_explanation(
                    ref,
                    domain=normalized_domain,
                    context=context,
                    source="invalid_input",
                )
            )
        if from_system is None:
            blocked = self._sentinel_result(text)
            if blocked is not None:
                return blocked._bind_explanation(
                    ref,
                    domain=normalized_domain,
                    context=context,
                    source="sentinel_blocklist",
                )

        result = self._resolve_flow.decide(
            text,
            normalized_domain=normalized_domain,
            context=context,
            from_system=from_system,
            deadline=deadline,
            on_detailed=on_detailed,
            trace_sink=trace_sink,
            id_only=id_only,
            use_matchers=use_matchers,
            matcher_answers=matcher_answers,
            matcher_call=matcher_call,
            built=built,
            policy=policy,
        )
        # The cache holds the decision itself, so each call applies its own rules.
        decision = result
        if policy is not None:
            result = policy.apply(decision, get_entity=self._code_lookup.get_entity)
        changed = result is not decision
        try:
            # The decision stands if it finished inside the budget. Hydration is
            # a point read, so time it spends past the deadline is not a timeout.
            check_deadline(deadline)
            if (
                include_entity
                and result.entity_id
                and result.is_resolved
                and result.entity is None
            ):
                result = self._hydrate(result, records)
        except TimeoutError:
            result = _TIMEOUT_RESULT.model_copy(update={"query_text": text})
            changed = False
        source = None
        if result.query_text is None:
            result = result.model_copy(update={"query_text": text})
            source = "invalid_input"
        elif result.status is ResolutionStatus.ERROR:
            source = "timeout" if ReasonCode.TIMEOUT in result.reasons else "row_error"
        elif from_system is not None:
            source = f"code.{from_system}"
        if changed:
            result._raw_decision = decision._bind_explanation(
                ref,
                domain=normalized_domain,
                context=context,
                timeout=timeout,
                source=source,
            )
        if (id_only and result.is_resolved) or (
            source is None
            and normalized_domain is None
            and context is None
            and timeout is None
        ):
            result._explainer = ref
            return result
        return result._bind_explanation(
            ref,
            domain=normalized_domain,
            context=context,
            timeout=timeout,
            source=source,
        )

    def _read_entity(self, pack_id: str | None, entity_id: str) -> EntityRecord | None:
        """Read the record of a result whose caller did not ask for the entity."""
        with Operation(self):
            return self._code_lookup.get_entity(pack_id, entity_id)

    def _hydrate(
        self,
        result: ResolutionResult,
        records: dict[tuple[str | None, str], EntityRecord | None] | None,
    ) -> ResolutionResult:
        """Read each pack-qualified record once per batch, isolating alias rows."""
        assert result.entity_id is not None
        key = (result.pack_id, result.entity_id)
        if records is not None and key in records:
            saved = records[key]
            entity = saved._detached() if saved is not None else None
        else:
            entity = self._code_lookup.get_entity(*key)
            if records is not None:
                records[key] = entity
        return (
            result.model_copy(update={"entity": entity})
            if entity is not None
            else result
        )

    @overload
    def resolve(
        self,
        text: None,
        *,
        to: _ResolveTarget = UNSET,
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> ResolutionResult: ...
    @overload
    def resolve(
        self,
        text: _LookupText | None,
        *,
        to: None,
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> ResolutionResult: ...
    @overload
    def resolve(
        self,
        text: _LookupText | None,
        *,
        to: _OmittedResolveTarget | None = UNSET,
        as_result: Literal[True],
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> ResolutionResult: ...
    @overload
    def resolve(
        self,
        text: _LookupText | None,
        *,
        to: _OmittedResolveTarget = UNSET,
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> ResolutionResult | str | None: ...
    @overload
    def resolve(
        self,
        text: _LookupText,
        *,
        to: type[EntityRecord],
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> EntityRecord | None: ...
    @overload
    def resolve(
        self,
        text: _LookupText,
        *,
        to: _TextTarget | _BundledCodeSystem,
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> str | None: ...
    @overload
    def resolve(
        self,
        text: _LookupText,
        *,
        to: Literal["aliases"],
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> list[str] | None: ...
    @overload
    def resolve(
        self,
        text: _LookupText,
        *,
        to: str,
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> _StringTargetResult: ...
    @overload
    def resolve(
        self,
        text: _LookupText,
        *,
        to: list[str],
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> str | None: ...
    def resolve(
        self,
        text: object,
        *,
        to: _ResolveTarget = UNSET,
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> _ResolveValue:
        """Resolve a single text string, optionally pivoting to a code or attribute.

        Args:
            text: The text or code to resolve.  ``str`` is used as-is.
                ``int`` and ``float`` are coerced to string (``840`` →
                ``"840"``; ``840.0`` → ``"840"``), matching the behaviour of
                :meth:`bulk` on numeric columns.  ``None`` returns a
                NO_MATCH result silently.  ``bool`` and all other types raise
                ``TypeError``.
            to: Target representation.  ``UNSET`` (default) uses the resolver's
                configured ``default_to`` spec when set, or returns a raw
                :class:`ResolutionResult` when no spec is configured.
                Passing ``...`` is equivalent to omitting ``to``.
                ``None`` (explicit) always returns a :class:`ResolutionResult`.
                A code-system name (``"iso3"``, ``"dcid"``) returns the matching
                code string.  An attribute name (``"continent"``, ``"name"``,
                ``"flag"``) returns that attribute.  ``EntityRecord`` returns the
                full entity record.  A list of names (``["iso3", "name"]``) is a
                fallback chain: the first name the entity has a value for wins,
                and the call returns that one string.  A chain takes the same
                names as :meth:`to`.
                IDE-known canonical values: ``"iso3"``, ``"iso2"``, ``"numeric"``,
                ``"name"``, ``"flag"``, ``"continent"``, ``"aliases"``.
            as_result: Return the full ``ResolutionResult`` even when a default
                output is configured — the readable equivalent of ``to=None``.
                Raises ``ValueError`` when combined with an explicit non-None
                ``to=`` (contradictory).
            domain: Optional domain pack(s) — ``"geo"`` or ``["geo", "org"]``.
                Only these are searched, whichever routing mode the resolver uses.
            context: Optional resolution context (as_of date, entity_types, etc.).
            from_system: Match only this exact code system. When omitted,
                use the normal pack rules for the query, independent of output.
            include_entity: When True, populate ``result.entity`` with the full
                :class:`EntityRecord`.  Defaults to ``False`` for
                ``Resolver.resolve()`` to avoid per-call overhead.  When ``to``
                is set (or a default spec is active), ``include_entity`` is forced
                to ``True`` internally.  Without it, ``iso2``, ``iso3``,
                ``name`` and ``flag`` of the result read the entity when used,
                and raise ``ResolutionError`` once the resolver is closed.
            timeout: Maximum seconds to wait.  Falls back to
                ``Resolver._default_timeout`` when ``None``.
            min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes
                and names, ``"acronym"`` adds acronym matches and ``"fts"`` adds
                full-text matches. Fuzzy matches and spelling corrections never
                qualify. Weaker candidates are dropped, and a call with none
                left returns NO_MATCH. ``None`` (default) accepts every match.
            prefer_types: Entity types that break a tie, such as
                ``"org.development_finance_provider"``. An ambiguous result
                resolves when exactly one of the entities that carry the query
                as a code or name has one of these types or a subtype.
                Omit to use the resolver's ``PreferTypes`` capability. ``None``
                leaves ties unbroken.

        Returns:
            - ``to=UNSET`` + no spec → :class:`ResolutionResult` (legacy).
            - ``to=UNSET`` + spec set → pivoted ``str | None`` (or raise on miss).
            - ``to=None`` or ``as_result=True`` → :class:`ResolutionResult`.
            - ``to="iso3"`` (or another code system) → ``str | None``. For a
              code system other than ``iso2``, ``iso3`` or ``numeric`` that an
              entity lacks, an attribute of the same name is returned instead.
              The static type assumes no attribute shares a bundled code-system
              name, which holds for the bundled data.
            - ``to="aliases"`` → ``list[str] | None``. Other attributes use
              their stored value types.
            - ``to=EntityRecord`` → :class:`EntityRecord` or ``None``.
            - ``to=[...]`` → ``str | None``.
            - ``text=None`` → :class:`ResolutionResult` even with a pivot.

        Raises:
            ValueError: If ``as_result=True`` combined with an explicit ``to=``
                (other than ``UNSET``, ``...``, or ``None``), if ``timeout <= 0``,
                or if ``min_tier`` is not a known tier.
            TypeError: If *text* is a ``bool``, ``bytes``, ``list``, ``tuple``,
                or any other unsupported type.  ``int`` and ``float`` are
                accepted (coerced); ``None`` is accepted (soft NO_MATCH).
            AmbiguousResolutionError: When pivoting and the result is ambiguous.
            ResolutionError: When pivoting and the lookup failed, for example by
                timing out.
            OutputMissingError: When the match has no value for ``to=``, or none
                for any name in a ``to=`` list. When ``to`` is omitted, the
                resolver's ``on_missing`` policy decides.
            UnknownCodeSystemError: When the match lacks ``to=`` and nothing
                loaded has a code system or attribute of that name.
            UnknownOutputError: When a ``to=`` list has such a name, or a
                ``name:`` token is malformed.
            RuntimeError: If the resolver has been closed.
        """
        if to is ...:
            to = UNSET
        if as_result and to is not UNSET and to is not None:
            raise ValueError("pass either to= or as_result=True, not both")

        if as_result:
            to = None
        chain: OutputSpec | None = None
        if isinstance(to, list):
            chain = self._compile_output(cast("list[str]", to), "auto")
            to = UNSET
        pivoting = to is not None and (
            to is not UNSET or chain is not None or self._output_spec is not None
        )
        if to is not UNSET and to is not None:
            validate_pivot_target(to)
        # An output that the match lacks is checked against the open stores.
        with Operation(self):
            result = self._resolve_input(
                text,
                domain=domain,
                context=context,
                from_system=from_system,
                include_entity=include_entity or pivoting,
                timeout=timeout,
                **self._match_rules(min_tier, prefer_types),
            )
            if from_system is not None and result._explicit_candidates:
                raise code_collision_error(result._explicit_candidates)
            if chain is not None and text is not None:
                return self._apply_chain(result, chain)
            return self._resolve_output(result, text=text, to=to)

    @staticmethod
    def _apply_chain(result: ResolutionResult, spec: OutputSpec) -> str | None:
        """Return the output of a single lookup, or raise the lookup's error."""
        entity = resolved_entity(result)
        return None if entity is None else apply_output(entity, spec, scalar=True)

    def _resolve_output(
        self, result: ResolutionResult, *, text: object, to: _ResolveTarget
    ) -> _ResolveValue:
        """Finish a scalar decision after callers have captured any literal tie."""
        if text is None or to is None:
            return result
        if to is UNSET:
            spec = self._output_spec
            return result if spec is None else self._apply_chain(result, spec)
        entity = resolved_entity(result)
        if entity is None:
            return None
        return cast(
            _ResolveValue,
            apply_target(
                entity,
                cast("str | type[EntityRecord]", to),
                scalar=True,
                known_systems=self.code_systems(),
                known_attributes=self._attribute_names,
            ),
        )

    def resolve_id(
        self,
        text: str,
        *,
        on_ambiguous: "Literal['raise', 'null', 'best']" = "raise",
        from_system: str | None = None,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> str | None:
        """Resolve text and return entity_id or None.

        Returns the entity ID for RESOLVED results, None for NO_MATCH,
        and handles AMBIGUOUS per ``on_ambiguous``.

        Args:
            text: Text to resolve.  ``str`` is used as-is.  ``int`` and
                ``float`` are coerced to string (``840`` → ``"840"``;
                ``840.0`` → ``"840"``), matching the behaviour of
                :meth:`bulk` on numeric columns.  ``None`` returns ``None``
                silently.  ``bool`` and all other types raise ``TypeError``.
            on_ambiguous: Behavior when multiple entities match.
                - ``"raise"`` (default): preserves the existing contract;
                  raises :class:`AmbiguousResolutionError` with candidates.
                - ``"null"``: returns ``None`` on ambiguity.
                - ``"best"``: returns the top ranked candidate's entity_id or
                  raises on an explicit code collision.
            from_system: Force-disambiguate input as a specific code system
                (e.g. ``"iso2"``).  When set, skips name resolution and goes
                directly to the code-lookup path.
            domain: Optional domain(s) to route to.
            context: Optional resolution context.
            timeout: Maximum seconds to wait.  Falls back to
                ``Resolver._default_timeout``.
            min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes
                and names, ``"acronym"`` adds acronym matches and ``"fts"`` adds
                full-text matches. Fuzzy matches and spelling corrections never
                qualify. Weaker candidates are dropped, and a call with none
                left returns NO_MATCH. ``None`` (default) accepts every match.
            prefer_types: Entity types that break a tie, such as
                ``"org.development_finance_provider"``. An ambiguous result
                resolves when exactly one of the entities that carry the query
                as a code or name has one of these types or a subtype.
                Omit to use the resolver's ``PreferTypes`` capability. ``None``
                leaves ties unbroken.

        Returns:
            Entity ID string, or None if no match.

        Raises:
            TypeError: If *text* is a ``bool``, ``bytes``, ``list``, or any
                other unsupported type.
            AmbiguousResolutionError: If ``on_ambiguous="raise"`` and the
                resolution is ambiguous, or if ``"best"`` encounters an
                explicit code collision.
            ResolutionError: If the resolution pipeline errored.
            ValueError: If ``on_ambiguous`` is not one of
                ``"raise"``, ``"null"``, or ``"best"``, or ``min_tier`` is not
                a known tier.
        """
        if on_ambiguous not in _ON_AMBIGUOUS_VALUES:
            raise ValueError(_on_ambiguous_error(on_ambiguous))
        policy = self._match_rules(min_tier, prefer_types)
        # Overridden scalar methods own their dispatch and result contract.
        if from_system is None and (
            type(self) is not Resolver
            or getattr(self.resolve, "__func__", None) is not _STANDARD_RESOLVE
            or getattr(self.resolve, "__self__", None) is not self
        ):
            rules: dict[str, Any] = {}
            if min_tier is not None:
                rules["min_tier"] = min_tier
            if not isinstance(prefer_types, _Unset):
                rules["prefer_types"] = prefer_types
            result = self.resolve(
                text,
                to=None,
                domain=domain,
                context=context,
                timeout=timeout,
                **rules,
            )
        else:
            # The rules read the candidates, which an ID projection drops.
            projection: dict[str, Any] = policy or (
                {"id_only": True} if type(self) is Resolver else {}
            )
            result = self._resolve_input(
                text,
                domain=domain,
                context=context,
                from_system=from_system,
                include_entity=False,
                timeout=timeout,
                **projection,
            )
        if result.is_resolved:
            return result.entity_id
        if result.is_ambiguous:
            candidate = select_ambiguous_candidate(result, on_ambiguous)
            return candidate.entity_id if candidate is not None else None
        if result.status == ResolutionStatus.ERROR:
            raise _resolution_error(text, result)
        return None  # NO_MATCH

    def require_id(
        self,
        text: str,
        *,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
    ) -> str:
        """Resolve text and return entity_id, or raise on failure.

        Args:
            text: Text to resolve
            domain: Optional domain(s) to route to
            context: Optional resolution context

        Returns:
            Entity ID string

        Raises:
            AmbiguousResolutionError: If resolution is ambiguous
            ResolutionError: For any other non-resolved status
        """
        # Pass to=None so a bound default_to spec does not pivot here.
        result = self.resolve(text, to=None, domain=domain, context=context)
        if result.is_resolved and result.entity_id is not None:
            return result.entity_id
        if result.is_ambiguous:
            raise _ambiguous_error(result)
        raise _resolution_error(text, result)

    def suggest(
        self,
        prefix: str,
        *,
        top_k: int = 10,
        domain: str | list[str] | None = None,
        entity_type: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        to: str | list[str] | None = None,
        fuzzy: "Literal['auto', 'always', 'never']" = "auto",
        timeout: float | None = None,
    ) -> "list":
        """Return a ranked typeahead suggestion list for *prefix*.

        Unlike :meth:`resolve`, ``suggest()`` always returns a ranked list and
        never raises a thresholded verdict.  Empty or whitespace-only prefixes
        return ``[]`` without touching the store.

        The result type is ``list[SuggestionResult]`` (importable from
        :mod:`resolvekit.core.model`).  ``SuggestionResult`` is a frozen
        Pydantic model with:

        - ``entity_id``, ``canonical_name``, ``entity_type``, ``pack_id``
        - ``match_class`` (:class:`~resolvekit.core.model.MatchClass`): how the
          candidate was found (``"exact_prefix"``, ``"token_prefix"``,
          ``"infix"``, ``"fuzzy"``).
        - ``fuzzy_score``: raw ``partial_ratio`` score (0-100) from RapidFuzz;
          ``None`` unless ``match_class == "fuzzy"``.
        - ``ranking_quality``: ``"ranked"`` when the tier has live prominence
          data (currently ``geo.country``); ``"unranked"`` otherwise.
        - ``display``: ``to=``-rendered output string; ``None`` on miss.
        - ``highlight_ranges``: Unicode **code-point** offsets (NOT UTF-16),
          end-exclusive, into ``display``; JS/browser callers must convert.

        Args:
            prefix: Partial query string (e.g. ``"unit"`` → United States, …).
            top_k: Maximum suggestions to return; clamped to [1, 100].
                Default 10.
            domain: Domain pack filter (e.g. ``"geo"``).  Same validation as
                :meth:`resolve`.
            entity_type: Sub-type filter within a domain (e.g.
                ``"geo.country"``).  Accepts a single string or list.
            context: Resolution hints, as a ``ResolutionContext`` or a plain ``dict``.
                Dict shorthand keys: ``country`` (ISO alpha-2/alpha-3 or a country
                name like ``"France"``), ``entity_types``, ``parent_ids``,
                ``languages``, ``attributes`` (pack-specific escape hatch), and
                ``as_of``. An empty dict is treated as no context. Unknown keys raise
                ``UnknownContextKeyError`` listing the valid keys.
                context is validated for shape but does not yet affect suggest ranking,
                so a parent that ``resolve()`` refuses, such as a name of several
                groups, raises no error here.
            to: Output code system or name variant for ``display`` (e.g.
                ``"iso3"``, ``"name"``), or a fallback list.  Overrides
                ``default_to`` for this call.  ``None`` (default) renders
                ``display`` with ``default_to``, or with ``canonical_name``
                when the resolver has no default.
            fuzzy: Fuzzy-matching policy.
                ``"auto"`` (default) — fuzzy on small non-denylisted tiers
                (bundled geo tiers ≤20 k names, excl. cities/admin2+).
                ``"always"`` — force fuzzy regardless (caller accepts noise).
                ``"never"`` — exact prefix / infix only.
            timeout: Per-call time budget in seconds.  Exceeding it returns
                partial results rather than raising, and ``0`` returns ``[]``.
                ``None`` falls back to the resolver's ``default_timeout``.

        Returns:
            ``list[SuggestionResult]``, sorted by match quality (best first),
            length at most ``top_k``.

        Raises:
            RuntimeError: If the resolver has been closed.
            UnknownContextKeyError: If *context* is a dict with unrecognised keys.
            ValueError: If *domain* contains dotted names (use *entity_type*
                instead) or *to* references an unknown code system.
        """
        hits, _, _ = self._suggest_with_evidence(
            prefix,
            top_k=top_k,
            domain=domain,
            entity_type=entity_type,
            context=context,
            to=to,
            fuzzy=fuzzy,
            timeout=timeout,
        )
        return hits

    def _suggest_with_evidence(
        self,
        prefix: str,
        *,
        top_k: int,
        domain: str | list[str] | None,
        entity_type: str | list[str] | None,
        context: ResolutionContext | dict[str, Any] | None,
        to: str | list[str] | None,
        fuzzy: Literal["auto", "always", "never"],
        timeout: float | None,
    ) -> tuple[
        list["SuggestionResult"], ResolutionContext | None, tuple[ReasonCode, ...]
    ]:
        """Keep validation and retrieval inside one admitted suggestion call."""
        with Operation(self):
            # A nested public suggestion owns its failures, even if its caller
            # is collecting evidence for a different query.
            token = retrieval_failures.set(())
            try:
                # A typeahead passes 0 once its own budget is spent.
                spent = timeout == 0 and not isinstance(timeout, bool)
                deadline = time.monotonic() if spent else self._deadline(timeout)
                try:
                    prepared = coerce_context(context, resolver=self, deadline=deadline)
                except TimeoutError:
                    return [], None, (ReasonCode.TIMEOUT,)
                if isinstance(prefix, str):
                    # Suggestions are not filtered by context, so a parent that the
                    # other calls refuse will do: a date before its list, a name of
                    # several groups, or a group with a date that cannot be read.
                    with suppress(ValueError):
                        self._warn_unmatchable_context(
                            prepared, prefix, deadline=deadline
                        )
                hits = self._suggest_flow.suggest(
                    prefix,
                    top_k=top_k,
                    domain=domain,
                    entity_type=entity_type,
                    context=prepared,
                    to=to,
                    fuzzy=fuzzy,
                    deadline=deadline,
                )
                return hits, prepared, retrieval_failures.get() or ()
            finally:
                retrieval_failures.reset(token)

    def bulk(
        self,
        *,
        values: Any,
        to: Any = UNSET,
        on_missing: Any = UNSET,
        output: "Literal['series', 'record', 'frame']" = "series",
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        not_found: "Literal['null', 'raise']" = "null",
        fill_value: str | None = None,
        on_error: "Literal['raise', 'null', 'keep']" = "raise",
        on_ambiguous: "Literal['null', 'raise', 'best']" = "null",
        crosswalk: "Crosswalk | None" = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
        timeout: float | None = None,
    ) -> Any:
        """Resolve a collection of values in bulk using this resolver.

        Delegates to the shared
        :func:`~resolvekit.core.api.bulk._bulk_dispatch` with ``self`` pinned
        as the resolver — the same dispatch the convenience-layer
        :func:`resolvekit.bulk` uses.

        Custom matchers are asked about all distinct texts first, in groups of
        their ``batch_size``. That time counts towards ``timeout``, and not
        towards the ``default_timeout`` of a row. When one fails, the rows of that
        group are errors and follow ``on_error``.

        Args:
            values: Input collection — ``pd.Series``, ``pl.Series``,
                ``numpy.ndarray``, ``list``, ``tuple``, or ``dict``
                (resolves the values and returns a same-keyed dict).
            to: Explicit pivot target.  ``UNSET`` (default) activates the
                resolver's configured ``default_to`` spec when set.  ``None``
                forces raw :class:`BulkResult` output.  A scalar code/attribute
                returns native shape directly.  A list of names is a fallback
                chain: each row gets the first value its entity has, in the same
                shape as a single name.
            on_missing: Miss policy override for the default output spec.
                ``UNSET`` (default) = defaults to the resolver's configured
                ``on_missing`` policy.  ``"raise"`` raises
                :class:`~resolvekit.errors.OutputMissingError` on the first
                resolved-but-missing entity, aborting the batch.  ``"null"``
                forces null silently.
                ``"auto"`` = null for bulk rows.  Applies to the default output
                chain and to ``to=``.
            output: ``"series"`` (default), ``"record"``, or ``"frame"``.
                Ignored when ``to`` is a scalar.
            domain: Optional domain filter.
            context: Optional resolution context broadcast to every row. A value can
                be a column with one entry for each row. A parent name that several
                groups share raises ``AmbiguousGroupError``, whatever ``on_error`` is.
            from_system: Force code-system for lookup.
            not_found: ``"null"`` (default) or ``"raise"``.
            fill_value: String to write in rows without a match. Cannot be
                combined with ``not_found="raise"``.
            on_error: ``"raise"`` (default), ``"null"``, or ``"keep"``.
            on_ambiguous: ``"null"`` (default), ``"raise"``, or ``"best"``.
            crosswalk: Optional :class:`~resolvekit.Crosswalk` that short-circuits
                resolution for matched values.  Values in the crosswalk bypass
                code-detection, ``on_ambiguous``, ``not_found``, and
                ``from_system`` entirely.  ``rk.IGNORE`` entries yield ``None``
                unconditionally.
            min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes
                and names, ``"acronym"`` adds acronym matches and ``"fts"`` adds
                full-text matches. Fuzzy matches and spelling corrections never
                qualify. Weaker candidates are dropped, and a row with none
                left is NO_MATCH. ``None`` (default) accepts every match.
            prefer_types: Entity types that break a tie, such as
                ``"org.development_finance_provider"``. An ambiguous result
                resolves when exactly one of the entities that carry the query
                as a code or name has one of these types or a subtype.
                Omit to use the resolver's ``PreferTypes`` capability. ``None``
                leaves ties unbroken.
                Neither rule applies to values in the crosswalk.
            timeout: Soft time budget in seconds, shared by all rows. Rows not
                reached in time are errors with the reason ``timeout`` and follow
                ``on_error``, so the default raises ``ResolutionError``. Rows
                finished in time, repeats of them and crosswalk entries are kept.
                Custom matchers are asked about all rows first, so if the budget
                ends during those calls no row is matched. ``None`` gives each row the
                resolver's ``default_timeout``, if it has one.

        Returns:
            Native shape when ``to`` is given or a default spec is active with
            ``output="series"``; :class:`BulkResult` otherwise.
        """
        return self._bulk_with_spec(
            values=values,
            spec=self._output_spec if to is UNSET else None,
            on_missing=on_missing,
            to=to,
            output=output,
            domain=domain,
            context=context,
            from_system=from_system,
            not_found=not_found,
            fill_value=fill_value,
            on_error=on_error,
            on_ambiguous=on_ambiguous,
            crosswalk=crosswalk,
            min_tier=min_tier,
            prefer_types=prefer_types,
            timeout=timeout,
        )

    def parse(
        self,
        text: str,
        *,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        to: str | list[str] | None = None,
        confidence_threshold: float | None = None,
        include_nil: bool = False,
        correct_spelling: bool = False,
        timeout: float | None = None,
    ) -> "ParseResult":
        """Extract and link every pack-known entity mention in ``text``.

        Returns a :class:`~resolvekit.core.parse.result.ParseResult` of
        :class:`~resolvekit.core.parse.result.ParsedEntity` (raw-input offsets,
        confidence, type, full ``.resolution.explain()``), ordered by ascending
        start offset.

        Two abstention channels: NIL spans (detected but below threshold,
        status=NO_MATCH) appear only with ``include_nil=True``; gate-rejected
        spans (sentinel/short-input/word-boundary) always live on
        ``ParseResult.dropped_spans`` as a debug channel and are never emitted
        as entities.  By default the result holds only resolved entities, so
        ``e.confidence`` is a float on the common path.

        Cost is ``O(spans x packs x passes x pipeline)``; each span is a full
        pipeline run.  Repeated surfaces of the same entity-type within one
        call hit the query cache; distinct surfaces miss.  When ``to=`` is set,
        one ``get_entity`` hydration per RESOLVED span is added (SQLite point
        read; not currently batched).  Use one Resolver per worker thread.

        Custom matchers are asked about the mentions that pass the gates, and that
        time counts towards ``timeout``. When one fails, its mentions are dropped
        and one warning gives their number.

        Args:
            text: Free-text input string.
            domain: Pack(s) to detect over.  ``None`` routes to all available.
            context: Resolution hints (country, as_of, etc.) broadcast to every
                span.
            to: Output pivot applied to each RESOLVED entity (e.g. ``"iso3"``).
                NIL spans get ``output=None``.  Does not collapse the result
                to a list; use ``.to_dataframe()["to"]`` for the column form.
            confidence_threshold: Minimum confidence to include a
                span.  ``None`` uses each pack's built-in threshold.
            include_nil: When ``True``, below-threshold detected spans are
                surfaced with ``status=NO_MATCH``; when ``False`` they are
                dropped (not included in ``entities`` or ``dropped_spans``).
            correct_spelling: Also find misspelt country names, such as
                "bangladseh". A word of six letters or more may be one edit from the
                name, a word of nine or more two edits, and it must point to one country. Exact mentions always win. Corrected entities have
                ``is_spelling_correction=True``, as do names of any type typed
                without their accents, which need no option.
            timeout: Soft budget in seconds, checked between packs and spans.
                Completed spans are kept and ``ParseResult.timed_out`` is set.
                Individual reads may overrun. ``None`` means no limit, whatever
                the resolver's ``default_timeout``.

        Returns:
            :class:`~resolvekit.core.parse.result.ParseResult` with
            ``entities`` sorted by start offset and a ``dropped_spans``
            debug channel.

        Raises:
            RuntimeError: If the resolver has been closed.
            ValueError: If ``confidence_threshold`` is not a number in
                ``[0.0, 1.0]``.
            UnknownDomainError: If ``domain`` names an unavailable pack.
        """
        parsed, _ = self._parse_with_evidence(
            text,
            domain=domain,
            context=context,
            to=to,
            confidence_threshold=confidence_threshold,
            include_nil=include_nil,
            correct_spelling=correct_spelling,
            timeout=timeout,
        )
        return parsed

    def _parse_with_evidence(
        self,
        text: Any,
        *,
        domain: str | list[str] | None,
        context: ResolutionContext | dict[str, Any] | None,
        to: str | list[str] | None,
        confidence_threshold: float | None,
        include_nil: bool,
        correct_spelling: bool = False,
        timeout: float | None = None,
        bulk: bool = False,
        matcher_call: "MatcherCall | None" = None,
    ) -> tuple["ParseResult", ResolutionContext | None]:
        """Return the document and its prepared context under the same admission."""
        with Operation(self):
            # default_timeout is a per-lookup budget. One document or column
            # holds many lookups, so only an explicit timeout can cut it short.
            deadline = self._deadline(timeout) if timeout is not None else None
            from resolvekit.core.api._pivot import apply_to_pivot
            from resolvekit.core.parse.engine import (
                ParseCall,
                ParseScope,
                parse_documents,
                target_packs,
            )
            from resolvekit.core.parse.result import ParseResult

            _validate_confidence_threshold(confidence_threshold)
            self._validate_parse_domain(domain)
            try:
                context = coerce_context(
                    context,
                    resolver=self,
                    deadline=math.inf if deadline is None else deadline,
                )
            except TimeoutError:
                return ParseResult(
                    entities=[],
                    dropped_spans=[],
                    _pack_failures=(("parse", (ReasonCode.TIMEOUT,)),),
                ), None
            if bulk:
                from resolvekit.core.api.bulk.native import _capture_input
                from resolvekit.core.parse.engine import coerce_to_str_list

                batch = _capture_input(text)
                if batch.kind == "dict":
                    import warnings

                    warnings.warn(
                        "parse_bulk(dict) parses the keys and will no longer be supported. "
                        "Pass list(mapping) for keys or list(mapping.values()) for values.",
                        DeprecationWarning,
                        stacklevel=3,
                    )
                rows = coerce_to_str_list(
                    batch.keys if batch.keys is not None else batch.items
                )
            else:
                rows = [text]
            for row in rows:
                if isinstance(row, str) and self._warn_unmatchable_context(
                    context, row, deadline=deadline
                ):
                    if context and context.parent_ids:
                        self._warn_parent_terms(context.parent_ids)
                    break
            call = ParseCall(
                backend=self,
                matchers=self._mention_matchers(deadline, matcher_call),
                include_nil=include_nil,
                correct_spelling=correct_spelling,
                deadline=deadline,
            )
            scope = ParseScope(
                target_packs(domain, self), context, confidence_threshold
            )
            entities, dropped = parse_documents(
                rows, scope=scope, call=call, tag_rows=bulk
            )
            entities = apply_to_pivot(
                entities, to, runner=self._runner, code_systems=self.code_systems()
            )
            parsed = ParseResult(
                entities=entities,
                dropped_spans=dropped,
                _pack_failures=tuple(call.failures),
            )
            return parsed, context

    def _mention_matchers(
        self, deadline: float | None, call: "MatcherCall | None" = None
    ) -> "ResolverMentionMatchers | None":
        """Return the custom matchers for one ``parse()`` call, if there are any.

        *call* continues earlier questions, whose replies are used again.
        """
        step = self._resolve_flow.matchers
        if step is None:
            return None
        from resolvekit.core.api.query.mentions import ResolverMentionMatchers

        return ResolverMentionMatchers(self, call or step.start(), deadline=deadline)

    def parse_bulk(
        self,
        *,
        values: Any,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        to: str | list[str] | None = None,
        confidence_threshold: float | None = None,
        include_nil: bool = False,
        correct_spelling: bool = False,
        timeout: float | None = None,
    ) -> "ParseResult":
        """Parse a column of free-text values into a ragged ParseResult.

        Each row produces zero or more
        :class:`~resolvekit.core.parse.result.ParsedEntity` objects; the
        result is an exploded flat list.  ``ParsedEntity.row_idx`` tags the
        source row (0-based) so consumers can re-join to the original column.
        ``.to_dataframe()`` yields the exploded table with columns
        ``[row_idx, surface, entity_id, entity_type, pack_id, status,
        confidence, start, end, to]``.  No cross-row deduplication.
        Use one Resolver per worker thread.

        Two abstention channels: ``include_nil=True`` surfaces
        detected-but-below-threshold spans as NIL entities; gate-rejected
        spans always land on ``ParseResult.dropped_spans``.

        Cost is ``O(rows x spans x packs x passes x pipeline)``.  When
        ``to=`` is set, resolved IDs are hydrated once per pack.  ``None``/NaN rows contribute zero
        entities (no crash).

        Custom matchers are asked about the mentions of all rows together, and that
        time counts towards ``timeout``. When one fails, its mentions are dropped
        and one warning gives their number.

        Args:
            values: Text column — ``list``, ``tuple``, ``pd.Series``,
                ``pl.Series``, or ``numpy.ndarray``.  Each element is the
                raw text for one row.
            domain: Pack(s) to detect over.  ``None`` routes to all available.
            context: Resolution hints broadcast to every span in every row.
            to: Output pivot applied to each RESOLVED entity.  ``None`` means
                no pivot; NIL spans always get ``output=None``.
            confidence_threshold: Minimum confidence.  ``None`` uses
                each pack's built-in threshold.
            include_nil: Surface detected-but-below-threshold spans when ``True``.
            correct_spelling: Also find misspelt country names, such as
                "bangladseh". A word of six letters or more may be one edit from the
                name, a word of nine or more two edits, and it must point to one country. Exact mentions always win. Corrected entities have
                ``is_spelling_correction=True``, as do names of any type typed
                without their accents, which need no option.
            timeout: Soft budget in seconds shared across all rows. Completed
                spans are kept and ``ParseResult.timed_out`` is set, in which
                case later rows may be missing. Individual reads may overrun.
                ``None`` means no limit, whatever the resolver's
                ``default_timeout``.

        Returns:
            :class:`~resolvekit.core.parse.result.ParseResult` with all rows
            concatenated.  Each entity carries its ``row_idx``.

        Raises:
            RuntimeError: If the resolver has been closed.
            TypeError: If ``values`` is an unsupported type.
            ValueError: If ``confidence_threshold`` is not a number in
                ``[0.0, 1.0]``.
            UnknownDomainError: If ``domain`` names an unavailable pack.
        """
        parsed, _ = self._parse_with_evidence(
            values,
            domain=domain,
            context=context,
            to=to,
            confidence_threshold=confidence_threshold,
            include_nil=include_nil,
            correct_spelling=correct_spelling,
            timeout=timeout,
            bulk=True,
        )
        return parsed

    def snap(
        self,
        *,
        query: str,
        candidates: list[str],
        max_distance: float = 0.5,
        to: Any = UNSET,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """Return the closest match among *candidates*.

        Delegates to the shared
        :func:`~resolvekit.core.api.search.snap._snap_dispatch` with ``self`` pinned
        as the resolver — the same dispatch the convenience-layer
        :func:`resolvekit.snap` uses.

        Args:
            query: The query string to match.
            candidates: Entity IDs or free-text labels to match against.
            max_distance: Confidence floor; below this threshold returns ``None``.
                Up to the default, an inexact match faces a further check. It passes
                when the query equals one of the candidate's names. Any other query
                must resemble one of those names or lead to the candidate in an
                unrestricted search, and must not exactly name an entity outside
                *candidates*. A larger value accepts looser matches.
            to: Explicit pivot target.  ``UNSET`` (default) activates the
                resolver's configured ``default_to`` spec when set.  ``None``
                (explicit) forces entity_id (pre-spec behavior).  An output that
                the match lacks raises, as in :meth:`resolve`.
            domain: Optional domain filter.
            context: Resolution hints, as a ``ResolutionContext`` or a plain ``dict``.
                Dict shorthand keys: ``country`` (ISO alpha-2/alpha-3 or a country
                name like ``"France"``), ``entity_types``, ``parent_ids``,
                ``languages``, ``attributes`` (pack-specific escape hatch), and
                ``as_of``. An empty dict is treated as no context. Unknown keys raise
                ``UnknownContextKeyError`` listing the valid keys.
            timeout: Time budget in seconds for the whole call, including the
                candidate labels and the context. ``ResolutionError`` is raised when
                it runs out. ``None`` gives each label and the country name in the
                context the resolver's ``default_timeout``, if it has one, and does
                not limit the search.

        Returns:
            The closest matching candidate, pivoted per the active output path,
            or ``None`` when no candidate is accepted.

        Raises:
            ResolutionError: If ``timeout`` runs out, or the lookup of a
                candidate label fails.
        """
        with Operation(self):
            return self._snap_with_spec(
                query=query,
                candidates=candidates,
                spec=self._output_spec if to is UNSET else None,
                max_distance=max_distance,
                to=to,
                domain=domain,
                context=context,
                timeout=timeout,
            )

    # ------------------------------------------------------------------
    # Private spec-apply helpers — single implementation of the apply-branch
    # shared by bound-spec paths (resolve/bulk/snap with self._output_spec)
    # and the OutputView forwarders.
    # ------------------------------------------------------------------

    def _resolve_with_spec(
        self,
        text: object,
        *,
        spec: OutputSpec,
        as_result: bool = False,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> "ResolutionResult | str | None":
        """Resolve *text* applying *spec* as the output chain.

        Used by :class:`~resolvekit.core.api.output_view.OutputView` so that
        both the bound-resolver path and the view share one implementation.
        The caller supplies the spec directly; this method does not consult
        ``self._output_spec``.
        """
        result = self._resolve_input(
            text,
            domain=domain,
            context=context,
            from_system=from_system,
            include_entity=not as_result,
            timeout=timeout,
            **self._match_rules(min_tier, prefer_types),
        )
        if from_system is not None and result._explicit_candidates:
            raise code_collision_error(result._explicit_candidates)
        if as_result:
            return result
        return self._apply_chain(result, spec)

    def _bulk_with_spec(
        self,
        *,
        values: Any,
        spec: "OutputSpec | None",
        on_missing: Any = UNSET,
        to: Any = UNSET,
        output: str = "series",
        domain: str | list[str] | None = None,
        context: "ResolutionContext | dict | None" = None,
        from_system: str | None = None,
        not_found: str = "null",
        fill_value: str | None = None,
        on_error: str = "raise",
        on_ambiguous: str = "null",
        crosswalk: "Crosswalk | None" = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
        timeout: float | None = None,
    ) -> Any:
        """Internal bulk dispatch wiring spec + on_missing inherit/override.

        ``on_missing=UNSET`` inherits the spec's policy; an explicit string
        overrides it.  ``_bulk_dispatch`` owns the per-call override logic; we
        resolve inherit-vs-override here and always pass a concrete string.
        """
        with Operation(self):
            from resolvekit.core.api.bulk import _bulk_dispatch

            if isinstance(to, list):
                spec = self._compile_output(
                    to, "auto" if on_missing is UNSET else on_missing
                )
                to = UNSET

            effective_on_missing: str
            if spec is not None and on_missing is UNSET:
                # Inherit the spec's own policy.
                effective_on_missing = spec.on_missing
            elif on_missing is UNSET:
                effective_on_missing = "auto"
            else:
                effective_on_missing = on_missing

            return _bulk_dispatch(
                resolver=self,
                values=values,
                to=to,
                output_spec=spec,
                on_missing=effective_on_missing,
                output=output,
                domain=domain,
                context=context,
                from_system=from_system,
                not_found=not_found,
                fill_value=fill_value,
                on_error=on_error,
                on_ambiguous=on_ambiguous,
                crosswalk=crosswalk,
                ask_matchers=partial(self._ask_matchers, suggestions=min_tier is None)
                if from_system is None and self._resolve_flow.matchers is not None
                else None,
                timeout=timeout,
                **self._match_rules(min_tier, prefer_types),
            )

    def _snap_with_spec(
        self,
        *,
        query: str,
        candidates: list[str],
        spec: "OutputSpec | None",
        max_distance: float = 0.5,
        to: Any = UNSET,
        domain: str | list[str] | None = None,
        context: "ResolutionContext | dict[str, Any] | None" = None,
        timeout: float | None = None,
    ) -> Any:
        """Internal snap dispatch threading output_spec."""
        from resolvekit.core.api.search.snap import _snap_dispatch

        deadline = self._deadline(timeout) if timeout is not None else None
        try:
            context = coerce_context(context, resolver=self, deadline=deadline)
            candidates = list(candidates)
            if (
                candidates
                and isinstance(query, str)
                and self._warn_unmatchable_context(
                    context,
                    query,
                    deadline=self._deadline(None) if deadline is None else deadline,
                )
                and context
                and context.parent_ids
            ):
                self._warn_parent_terms(context.parent_ids)

            return _snap_dispatch(
                resolver=self,
                query=query,
                candidates=candidates,
                max_distance=max_distance,
                to=to,
                domain=domain,
                context=context,
                output_spec=spec,
                deadline=deadline,
            )
        except TimeoutError:
            if deadline is None:
                raise
            raise _resolution_error(query, _TIMEOUT_RESULT) from None

    def to(
        self,
        output: "str | list[str]",
        *,
        on_missing: "Literal['raise','null','auto']" = "auto",
    ) -> "OutputView":
        """Return an :class:`~resolvekit.core.api.output_view.OutputView` bound to *output*.

        The view forwards ``resolve``/``bulk``/``snap`` applying the compiled
        output spec; ``resolve_id`` always returns entity_id (unaffected).

        Args:
            output: Code system, attribute or name variant, or a fallback chain
                list (e.g. ``"iso3"`` or ``["iso3", "name"]``). The view returns
                every value as text.
            on_missing: Miss policy — ``"auto"`` (default), ``"raise"``, or
                ``"null"``.  See ``Resolver.__init__`` for semantics.

        Returns:
            An :class:`~resolvekit.core.api.output_view.OutputView` instance.
        """
        # Deferred import to avoid the import cycle: output_view imports Resolver
        # (TYPE_CHECKING only), and this method is the only call site.
        from resolvekit.core.api.output_view import OutputView

        return OutputView(
            _resolver=self,
            _spec=self._compile_output(output, on_missing),
        )

    def _describe_lookup(
        self,
        text: object,
        *,
        domain: str | list[str] | None,
        context: ResolutionContext | None,
        from_system: str | None,
        timeout: float | None,
        trace_sink: TraceSink | None = None,
        matcher_answers: "RowAnswers | None" = None,
    ) -> tuple[Query | None, PipelineResult]:
        query: Query | None = None
        pipeline: PipelineResult | None = None

        def collect(prepared: Query, details: PipelineResult) -> None:
            nonlocal query, pipeline
            query, pipeline = prepared, details

        result = self._resolve_input(
            text,
            domain=domain,
            context=context,
            from_system=from_system,
            include_entity=False,
            timeout=timeout,
            on_detailed=collect,
            trace_sink=trace_sink,
            matcher_answers=matcher_answers,
        )
        if from_system is not None and result._explicit_candidates:
            raise code_collision_error(result._explicit_candidates)
        if pipeline is None or ReasonCode.TIMEOUT in result.reasons:
            return None, PipelineResult(result=result, pack_id=result.pack_id)
        details = PipelineResult(
            result=result, candidates=pipeline.candidates, pack_id=pipeline.pack_id
        )
        details._set_pack_normalizations(pipeline._pack_normalizations)
        return query, details

    def resolve_explained(
        self,
        text: object,
        *,
        domain: str | list[str] | None = None,
        context: ResolutionContext | None = None,
        from_system: str | None = None,
        verbosity: "Verbosity | str" = Verbosity.STANDARD,
        timeout: float | None = None,
        _matcher_answers: "RowAnswers | None" = None,
    ) -> ExplainedResolution:
        """Resolve with tracing and return the decision and its scorecard.

        This method implements the ``Explainer`` protocol used by
        ``result.explain()`` to replay a query.
        """
        if isinstance(verbosity, str):
            verbosity = Verbosity(verbosity)
        sink = MemoryTraceSink()
        query, pipeline = self._describe_lookup(
            text,
            domain=domain,
            context=context,
            from_system=from_system,
            timeout=timeout,
            trace_sink=sink,
            matcher_answers=_matcher_answers,
        )
        card = ScorecardBuilder(verbosity=verbosity).build(
            query=query,
            result=pipeline.result,
            candidates=pipeline.candidates,
            pack_id=pipeline.pack_id,
            trace_events=sink.get_events() if query is not None else None,
            source=pipeline.result._explanation_source,
            pack_normalizations=pipeline._pack_normalizations,
        )
        return ExplainedResolution(pipeline.result, card)

    def resolve_detailed(
        self,
        text: object,
        *,
        domain: str | list[str] | None = None,
        context: ResolutionContext | None = None,
        from_system: str | None = None,
        timeout: float | None = None,
    ) -> PipelineResult:
        """Resolve and return the full pipeline result with available candidates."""
        _, pipeline = self._describe_lookup(
            text,
            domain=domain,
            context=context,
            from_system=from_system,
            timeout=timeout,
        )
        return pipeline

    def _invalid_query_result(
        self, reason: ReasonCode = ReasonCode.INVALID_QUERY
    ) -> ResolutionResult:
        """Return a stable result for empty / whitespace-only / non-string queries."""
        return self._query_preparer.invalid_query_result(reason)

    def _normalize(self, text: str, pack_id: str | None = None) -> NormalizedText:
        """Normalize text using configured normalizer."""
        return self._query_preparer.normalize(text, pack_id)

    def _prepare_query(
        self,
        text: str,
        context: ResolutionContext | None,
        domains: frozenset[str] | None,
    ) -> tuple[Query, ResolutionContext]:
        """Validate and prepare query for resolution."""
        return self._query_preparer.prepare_query(text, context, domains)

    def store_for_domain(self, domain: str) -> "EntityStore":
        """Return the EntityStore backing this resolver for the given domain.

        Args:
            domain: Exact domain pack ID (e.g. ``"geo"`` or ``"org"``).

        Returns:
            The :class:`~resolvekit.core.store.EntityStore` for that domain.

        Raises:
            ValueError: If no store is found for the given domain.
        """
        return self._runner.store_for_domain(domain)

    # ------------------------------------------------------------------
    # BYOD verbs: from_records + augment
    # ------------------------------------------------------------------

    @classmethod
    @_refuse_confidence_threshold(f"use {THRESHOLD_REPLACEMENT}")
    def from_records(
        cls,
        data: Any,
        *,
        domain: str = "custom",
        namespace: str | None = None,
        name: "str | list[str]",
        id: str | None = None,
        aliases: "str | list[str] | None" = None,
        codes: "list[str] | dict[str, str] | None" = None,
        attrs: "list[str] | Literal['rest'] | None" = None,
        entity_type: "str | Column | EntityType | None" = None,
        cache: bool = True,
        warm: bool = True,
        capabilities: Sequence[Capability] | _Unset = UNSET,
        **resolver_kwargs: Any,
    ) -> "Resolver":
        """Stand up a standalone resolver from user-supplied records.

        Every row mints a new entity under ``<namespace>/<id>``; there is no
        base to link against.  Pass ``attrs="rest"`` to keep all unlisted
        columns as entity attributes; the default drops them.

        ``data`` is positional by convention — consistent with ``resolve(text,
        *,…)`` / ``parse`` / ``bulk`` where the *subject* is positional and
        *options* are keyword-only.

        When the same ``id`` value appears in more than one row, the first
        occurrence's ``canonical_name`` and ``entity_type`` win; later rows
        with the same ``id`` do not replace them but still contribute their
        codes and aliases, which accumulate onto the entity.  The build is
        sized for up to ~1e5 rows; larger inputs are accepted but will be slower.

        Args:
            data: Records in any supported form — ``list[dict]``, ``dict``
                (id→record), CSV/JSON/JSONL file path, or a pandas/polars
                DataFrame (duck-typed; neither library is imported).
            domain: Domain pack — ``"custom"`` (default, zero-config),
                ``"geo"``, or ``"org"`` to reuse richer domain semantics.
            namespace: Entity-ID prefix (e.g. ``"my_widgets"``).  Defaults to
                *domain*.  Must match ``^[a-zA-Z0-9][a-zA-Z0-9_-]*$``.
            name: Required — canonical name column name(s).
            id: Column whose values become entity-ID seeds.  Sequential integers
                are assigned when ``None``.
            aliases: Alias column name(s).
            codes: Code columns.  List form ``["sku"]`` → system name equals
                column name.  Dict form ``{"sku": "product_code"}`` → system →
                column.
            attrs: Attribute columns, ``"rest"`` (keep all unlisted), or
                ``None`` (default — drop unlisted).
            entity_type: Column name or literal to stamp on all entities.
            cache: Cache the built pack on disk under the configured cache
                directory.  ``True`` (default) reuses an identical-input build on
                subsequent calls; ``False`` always rebuilds to a fresh temp dir.
            warm: Start a background index warm-up on construction (see
                ``Resolver.__init__`` for full docs).
            **resolver_kwargs: Forwarded verbatim to
                :meth:`from_datapacks` (e.g. ``routing_mode``,
                ``default_timeout``).

        Note:
            ``from_records`` does not accept a ``columns=`` shorthand (unlike
            :meth:`augment`).  To map a non-standard column name, pass the
            actual column name directly — e.g. ``name="country_name"`` or
            ``codes={"iso3": "iso3_col"}``.

        Returns:
            A new :class:`Resolver` resolving against the built pack.

        Raises:
            ValueError: If *namespace* (or *domain* when *namespace* is unset)
                contains disallowed characters (path-traversal guard).
            ValueError: If *name* is missing or a *codes* column does not exist
                in the records.
        """
        from resolvekit.core.byod.prepare import (
            cleanup_failed_open,
            prepare_standalone_pack,
        )
        from resolvekit.core.catalogue.opening import finish_open

        target = resolver_kwargs.get("default_to")
        if isinstance(target, list):
            resolver_kwargs["default_to"] = target.copy()
        matching = _matching_options(capabilities)
        outcome = prepare_standalone_pack(
            data=data,
            domain=domain,
            namespace=namespace,
            name=name,
            id=id,
            aliases=aliases,
            codes=codes,
            attrs=attrs,
            entity_type=entity_type,
            cache=cache,
        )

        with cleanup_failed_open(outcome.pack_dir, cache=cache):
            # A failed open must be able to delete private files immediately.
            resolver = cls.from_datapacks(
                datapack_paths=[outcome.pack_dir],
                domains=[domain],
                warm=False,
                **matching,
                **resolver_kwargs,
            )
            directories = () if cache else (SharedDirectory(outcome.pack_dir),)
            return finish_open(resolver, directories, warm=warm)

    @overload
    def augment(
        self,
        data: Any,
        *,
        link_on: list[str],
        columns: "dict[str, str] | None" = None,
        add_codes: "list[str] | dict[str, str] | None" = None,
        add_aliases: "str | list[str] | None" = None,
        add_attrs: "list[str] | Literal['rest'] | None" = None,
        on_miss: "Literal['mint', 'skip', 'error']" = "skip",
        namespace: str | None = None,
        return_report: Literal[False] = False,
        cache: bool = True,
    ) -> "Resolver": ...

    @overload
    def augment(
        self,
        data: Any,
        *,
        link_on: list[str],
        columns: "dict[str, str] | None" = None,
        add_codes: "list[str] | dict[str, str] | None" = None,
        add_aliases: "str | list[str] | None" = None,
        add_attrs: "list[str] | Literal['rest'] | None" = None,
        on_miss: "Literal['mint', 'skip', 'error']" = "skip",
        namespace: str | None = None,
        return_report: Literal[True],
        cache: bool = True,
    ) -> "AugmentResult": ...

    def augment(
        self,
        data: Any,
        *,
        link_on: list[str],
        columns: "dict[str, str] | None" = None,
        add_codes: "list[str] | dict[str, str] | None" = None,
        add_aliases: "str | list[str] | None" = None,
        add_attrs: "list[str] | Literal['rest'] | None" = None,
        on_miss: "Literal['mint', 'skip', 'error']" = "skip",
        namespace: str | None = None,
        return_report: bool = False,
        cache: bool = True,
    ) -> "Resolver | AugmentResult":
        """Attach extra codes, aliases, or attributes to this resolver's base entities.

        Links each row against the visible catalogue, then creates a resolver
        with a verified overlay and fresh query caches.

        ``data`` is positional — consistent with the rest of the BYOD/resolve
        surface.

        ``"name"`` in *link_on* matches exact stored names and aliases. The
        input label comes from ``columns["name"]`` or the ordinary ``name``
        field, with a sole supplied alias as a fallback for legacy rows.

        *namespace* is used only when ``on_miss="mint"``; it prefixes newly
        minted entity IDs.  When unset, the base domain is used.

        Args:
            data: Records to augment with — any supported BYOD source.
            link_on: Ordered list of systems to try for linking.  Each entry
                must be ``"name"`` or a system present in
                ``self.code_systems()``.  Empty list is rejected (use
                :meth:`from_records` to stand up a standalone pack).
            columns: Role/system → column-name override for the record schema.
            add_codes: Code columns to write. A dict maps systems to output
                columns independently from the lookup columns in ``columns``.
            add_aliases: Alias column name(s) to add.
            add_attrs: Attribute columns to add, or ``"rest"`` for all
                unlisted columns.
            on_miss: Behaviour for rows that do not link —
                ``"skip"`` (default, drops the row),
                ``"mint"`` (creates a new entity after an evaluated miss with
                a usable label),
                ``"error"`` (raises ``ValueError``).
            namespace: Entity-ID prefix for minted rows.  Required when
                ``on_miss="mint"`` and the default domain prefix is not
                desired.  Must match ``^[a-zA-Z0-9][a-zA-Z0-9_-]*$``.
            return_report: When ``True``, return an :class:`AugmentResult`
                carrying the new resolver and tally counters.  The default
                returns only the resolver.  When the overlay is served from
                the cache (``cache=True`` and identical inputs), tally counters
                are read from a ``byod_tally.json`` sidecar persisted at build
                time and returned faithfully — they are identical to those from
                the original fresh build.
            cache: Reuse an identical overlay build when using the built-in
                resolver and backend. ``False`` always builds privately.

        Returns:
            A new :class:`Resolver` (or :class:`AugmentResult` when
            ``return_report=True``) composing the original base + overlay.

        Warns:
            UserWarning: If no row was linked or added, or if the table has no column for an
                entry in *link_on*. The message gives the row counts.

        Raises:
            ValueError: If *link_on* is empty.
            ValueError: If any *link_on* entry is not ``"name"`` and not in
                ``self.code_systems()``.
            ValueError: If the table lacks a column named in *add_codes*,
                *add_aliases* or *add_attrs*, or one that *columns* maps to.
                *columns* does not apply to *add_attrs*.
            ValueError: If *namespace* contains disallowed characters.
            ValueError: If this resolver has more than one domain and the
                target domain is ambiguous.
            RuntimeError: If the resolver has been closed.
        """
        from resolvekit.core.byod.prepare import (
            cleanup_failed_open,
            prepare_augment_pack,
        )
        from resolvekit.core.byod.result import overlay_report

        # Bind subclass callbacks only after preparation captures the options.
        def get_store(domain: str) -> "EntityStore":
            return self.store_for_domain(domain)

        # Keep the runtime through intake and pin files independently.
        # A custom loader may close a reader before it finishes reopening.
        with Operation(self), self._reserve_files():
            # Pack bytes identify link semantics only for the built-in lookup path.
            cache = (
                cache
                and type(self) is Resolver
                and self._compiled is not None
                and type(self._runner) is MultiPackRunner
                and getattr_static(self, "store_for_domain")
                is Resolver.store_for_domain
                and getattr_static(self._runner, "store_for_domain")
                is MultiPackRunner.store_for_domain
            )
            prep = prepare_augment_pack(
                data=data,
                link_on=link_on,
                columns=columns,
                add_codes=add_codes,
                add_aliases=add_aliases,
                add_attrs=add_attrs,
                on_miss=on_miss,
                namespace=namespace,
                cache=cache,
                loaded_modules=self._loaded_modules,
                loaded_overlays=self._loaded_overlays,
                store_for_domain=get_store,
            )

            with cleanup_failed_open(prep.outcome.pack_dir, cache=cache):
                new_resolver = self._open_augmented(prep)

        if return_report:
            return overlay_report(new_resolver, prep.outcome)
        return new_resolver

    def _open_augmented(self, prep: "AugmentPrep") -> "Resolver":
        """Reopen the original catalogue with one extra layer and fresh caches."""
        selection = CatalogueSelection(
            prep.base_packs, (*prep.prior_overlays, prep.output)
        )
        private = SharedDirectory(prep.outcome.pack_dir) if prep.private else None
        return self._reopen(selection, self._open_options(), private)

    def _open_options(self) -> OpenOptions:
        """Return the captured open settings without caches or runner state."""
        return self._options

    def _reserve_files(self) -> ExitStack:
        with ExitStack() as leases:
            for directory in self._directories:
                leases.callback(directory.acquire())
            return leases.pop_all()

    def _reopen(
        self,
        selection: CatalogueSelection,
        options: OpenOptions,
        private: SharedDirectory | None = None,
    ) -> "Resolver":
        """Open a peer transactionally, delaying warm-up until identity is checked."""
        from resolvekit.core.catalogue.opening import open_catalogue

        return open_catalogue(
            type(self),
            options,
            paths=[pack.load_path for pack in selection.packs],
            domains=selection.domains,
            directories=self._directories
            if private is None
            else [*self._directories, private],
            cache=self._retained_composition_cache,
            original=selection,
        )


# Preserve public dispatch when integrations wrap or replace the scalar method.
_STANDARD_RESOLVE = Resolver.resolve
