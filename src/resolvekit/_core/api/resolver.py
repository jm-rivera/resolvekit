"""Public API facade for resolution."""

import logging
import math
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import replace
from datetime import date
from functools import cached_property, partial
from inspect import getattr_static, signature
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    NoReturn,
    SupportsIndex,
    cast,
    overload,
)

if TYPE_CHECKING:
    from resolvekit._core.api.diagnostics import _DiagnosticsNamespace
    from resolvekit._core.api.groups import Group, GroupFinder, GroupList
    from resolvekit._core.api.info import ResolverInfo
    from resolvekit._core.api.loading.capabilities import OpenCapabilities
    from resolvekit._core.api.output_view import OutputView
    from resolvekit._core.api.query.capabilities import CapabilityCall
    from resolvekit._core.api.query.mentions import ResolverMentionCapabilities
    from resolvekit._core.byod.prepare import AugmentPrep
    from resolvekit._core.byod.result import AugmentResult
    from resolvekit._core.catalogue import Snapshot
    from resolvekit._core.model.bulk_result import BulkColumn, BulkResult
    from resolvekit._core.model.capability_answers import RowAnswers
    from resolvekit._core.model.result import SuggestionResult
    from resolvekit._core.parse.result import ParseResult
    from resolvekit._core.registry import ParsePolicy
    from resolvekit.specs import Column, EntityType

from resolvekit._core._retrieval_health import NO_FAILURES, retrieval_failures
from resolvekit._core._warmup import background_warmup
from resolvekit._core.api.cache import _QueryCache
from resolvekit._core.api.entities.containment import (
    ContainmentAPI,
    output_values,
    select_container,
)
from resolvekit._core.api.entities.lookup import resolve_exact_reference
from resolvekit._core.api.entities.relations import related_entities
from resolvekit._core.api.loading import (
    _build_resolver_from_paths,
    _resolve_requested_module_paths,
)
from resolvekit._core.api.output_spec import (
    OutputSpec,
    OutputTarget,
    apply_output,
    apply_target,
    compile_output_spec,
    compile_target,
    list_output_error,
    read_target,
    resolved_entity,
)
from resolvekit._core.api.policies import (
    IdOnAmbiguous,
    OnAmbiguous,
    OnError,
    OnNoMatch,
    OnNoValue,
    SuggestFuzzy,
    ViewOnNoValue,
    check_policy,
)
from resolvekit._core.api.query.codes import (
    CodeLookup,
    code_collision_error,
    select_ambiguous_candidate,
)
from resolvekit._core.api.query.context import (
    _normalize_domain,
    coerce_context,
    hints_only,
)
from resolvekit._core.api.query.context_checks import ContextChecks
from resolvekit._core.api.query.flow import ResolveFlow
from resolvekit._core.api.query.groups import apply_group_preference_tiebreak
from resolvekit._core.api.query.match_policy import (
    MinTier,
    TypePreference,
    match_policy_options,
    warn_caller,
)
from resolvekit._core.api.query.operation import Operation
from resolvekit._core.api.query.prepare import QueryPreparer
from resolvekit._core.api.resolver_spec import (
    DEFAULT_CACHE_SIZE,
    DEFAULT_MAX_QUERY_LENGTH,
    ResolverSpec,
)
from resolvekit._core.api.search.suggest import SuggestFlow
from resolvekit._core.arguments import (
    REMOVED_BULK_ARGUMENTS,
    refuse_arguments,
    refuse_code_arguments,
)
from resolvekit._core.catalogue.opened import OpenedCatalogue
from resolvekit._core.catalogue.options import (
    REMOVED_OPTIONS,
    MatchingOptions,
    OpenOptions,
)
from resolvekit._core.catalogue.options import (
    ResolverLoadOptions as _ResolverLoadOptions,
)
from resolvekit._core.catalogue.selection import CatalogueSelection, SharedDirectory
from resolvekit._core.config import UNSET, _Unset
from resolvekit._core.datapack import LoadedDataPack
from resolvekit._core.engine import (
    MultiPackRunner,
    PipelineResult,
)
from resolvekit._core.engine.interfaces import _TIMEOUT_RESULT, ResolverBackend
from resolvekit._core.engine.multi_runner import scoped
from resolvekit._core.engine.validity import dates_note
from resolvekit._core.entity_types import check_entity_types, has_type
from resolvekit._core.errors import (
    _ambiguous_error,
    _resolution_error,
)
from resolvekit._core.errors_base import ResolvekitWarning
from resolvekit._core.explain import (
    MemoryTraceSink,
    ScorecardBuilder,
    TraceSink,
    Verbosity,
)
from resolvekit._core.explain.result_types import ExplainedResolution
from resolvekit._core.linking.containment import (
    HIERARCHY_TYPES,
    counts_country_links,
)
from resolvekit._core.model import (
    CandidateSummary,
    EntityRecord,
    NormalizedText,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.entity_attributes import (
    _BundledCodeSystem,
    validate_pivot_target,
)
from resolvekit._core.model.row_outcome import is_corrected
from resolvekit._core.store.sqlite import SQLiteTuning
from resolvekit._core.util.dates import coerce_as_of
from resolvekit._core.util.fork import reset_in_forked_child
from resolvekit._core.util.lookup_input import _LookupText, coerce_lookup_input
from resolvekit._core.util.normalization import (
    NormalizationProfile,
    TextNormalizer,
)
from resolvekit._core.util.sentinel import DEFAULT_BLOCKLIST, SentinelBlocklist
from resolvekit._core.util.user_warnings import warn_user
from resolvekit.capabilities import (
    Capability,
    DefaultMatching,
    ResolverProfile,
    ResolverSettings,
)
from resolvekit.capabilities._compiler import (
    BoundCapability,
    freeze_capabilities,
)
from resolvekit.capabilities._saved import (
    capability_classes,
    restore_capabilities,
)

type _ResolveTarget = str | list[str] | type[EntityRecord] | None
type _TextTarget = Literal["iso3", "iso2", "name", "continent"]
type _ScalarOutput = str | int | float | bool | None
type _StringTargetResult = _ScalarOutput | list[str]
type _OutputValue = EntityRecord | _StringTargetResult
type _ResolveValue = ResolutionResult | _OutputValue

logger = logging.getLogger(__name__)

# A query often follows at once, so the background warm-up lets it go first.
_WARMUP_DELAY_SECONDS = 0.05


def _validate_min_score(value: object) -> None:
    """Refuse a ``min_score`` that is not a number in [0.0, 1.0], before parsing."""
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"min_score={value!r} is not valid; expected a number in [0.0, 1.0] or None"
        )
    if not 0.0 <= value <= 1.0:
        raise ValueError(
            f"min_score={value!r} is out of range; "
            "expected a number in [0.0, 1.0] or None"
        )


# Shared default used when callers pass context=None.
_DEFAULT_CONTEXT = ResolutionContext()

_NO_STORE = (
    "there is no replacement, because the stores are internal; read the data with "
    "entity(), names(), related() and within()"
)
_REMOVED_NAMES = {
    "members_of": (
        'use group("G20").countries(), or group("G20").countries(to="iso3") for '
        "codes, with the name of your group. members() also returns the members that "
        "are no country"
    ),
    "is_member": 'use group("G20").contains("France")',
    "known_groups": "use groups()",
    "resolve_explained": "use resolve(...).explain()",
    "resolve_detailed": (
        "use resolve(), which gives the candidates, and explain() on its result for "
        "their evidence"
    ),
    "available_packs": "use domains",
    "data_version_summary": "use info.data_version",
    "pack_normalizers": (
        "there is no replacement, because the normalizers are internal"
    ),
    "store_for": _NO_STORE,
    "store_for_domain": _NO_STORE,
}

assert ResolutionContext.model_config.get("frozen", False), (
    "ResolutionContext must remain frozen — _DEFAULT_CONTEXT singleton "
    "depends on it for cache key stability."
)


# ExplainedResolution is re-exported for importers of this module.
__all__ = ["ExplainedResolution", "Resolver"]


def _matching_options(capabilities: Sequence[Capability] | _Unset) -> MatchingOptions:
    """Freeze caller-owned sequences before discovery, row iteration or callbacks.

    Omitted capabilities stay omitted, so a subclass constructor's default applies.
    """
    if isinstance(capabilities, _Unset):
        return {}
    return {"capabilities": freeze_capabilities(capabilities)}


class Resolver:
    """High-level API for entity resolution.

    Supports two modes:
    1. Direct runner injection for advanced embedding
    2. Module/datapack loading via from_modules() or from_datapacks()

    Key methods:
        resolve, bulk: match names and codes to entities
        snap: pick the closest of your own candidates
        entity: look up an ``EntityRecord`` by name, code or ID
        related: follow relations forward (``contained_in``, etc.)
        within: entities contained in a place or group
        group, groups: country groups by publisher, and their members
        parse, parse_bulk: extract entity mentions from free text
        from_records, augment: bring your own data

    Example (multi-pack):
        resolver = Resolver.from_modules(module_ids=["geo.countries", "org.institutions"])
        result = resolver.resolve("United States")
        print(result.entity_id)  # "country/USA"

    Example (direct runner injection):
        resolver = Resolver(runner=MultiPackRunner(packs=packs, stores=stores))
        result = resolver.resolve("US")
    """

    @refuse_arguments(
        **REMOVED_OPTIONS
        | {"confidence_threshold": "pass score_threshold= to the decision policy"}
    )
    def __init__(
        self,
        runner: ResolverBackend,
        *,
        normalizer: TextNormalizer | None = None,
        pack_profiles: dict[str, NormalizationProfile] | None = None,
        max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
        loaded_modules: dict[str, list[LoadedDataPack]] | None = None,
        loaded_overlays: list[LoadedDataPack] | None = None,
        cache_size: int = DEFAULT_CACHE_SIZE,
        sqlite_tuning: SQLiteTuning | None = None,
        default_timeout: float | None = None,
        sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
        warm: bool = True,
    ) -> None:
        """Initialize Resolver.

        Args:
            runner: A ``MultiPackRunner`` or another ``ResolverBackend``.
            normalizer: Optional text transform before the loaded pack's matching
                profile. Raw input remains available for code and case checks.
            pack_profiles: Domain-specific normalization profiles (optional)
            max_query_length: Maximum query length before truncation, at least 1
                (default: 1000)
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
                ``__init__`` opens no store with it, and keeps it for the
                resolvers that :meth:`variant` and :meth:`augment` open.
            default_timeout: Default per-call timeout in seconds.  Per-call
                ``timeout=`` overrides this value.  ``None`` means no limit.
                Any other value must be positive and finite.
                ``parse()`` and ``parse_bulk()`` do not use it.
            sentinel_blocklist: Set of normalized forms that are treated as
                placeholder / junk input and returned as NO_MATCH without
                consulting the pipeline.  Defaults to ``SentinelBlocklist()``
                (covers "unknown", "n/a", "null", "999", etc.).

                To extend the defaults::

                    from resolvekit import SentinelBlocklist
                    blocklist = SentinelBlocklist(extra={"lorem", "ipsum"})
                    resolver = Resolver.auto(sentinel_blocklist=blocklist)

                To disable the blocklist entirely::

                    resolver = Resolver.auto(sentinel_blocklist=None)
            warm: When ``True`` (default), start a background daemon thread
                that reads the index of names. A query that arrives before it is
                done waits for it. With ``False``, the first query reads it.
        """
        self._runner = runner
        self._normalizer = normalizer or TextNormalizer()
        self._directories: list[SharedDirectory] = []
        self._leases = ExitStack()
        # Whether from_records() numbered the entities, for want of an id= column.
        self._ids_follow_rows = False
        # What the open() methods of custom capabilities returned.
        self._open_capabilities: OpenCapabilities | None = None
        self._pack_profiles = pack_profiles or {}
        self._max_query_length = max_query_length
        self._loaded_modules = loaded_modules or {}
        self._loaded_overlays: list[LoadedDataPack] = loaded_overlays or []
        # The loader replaces it. An injected runner has none of this.
        self._opened = OpenedCatalogue()
        self._profile: ResolverProfile | None = None
        from resolvekit._core.datapack import retained_composition_cache

        self._retained_composition_cache = retained_composition_cache()
        self._selection = CatalogueSelection(
            tuple(pack for packs in self._loaded_modules.values() for pack in packs),
            tuple(self._loaded_overlays),
        )
        self._sentinel_blocklist = sentinel_blocklist
        self._options = OpenOptions(
            trace=False,
            normalizer=normalizer,
            max_query_length=max_query_length,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            sentinel_blocklist=sentinel_blocklist,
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

        self._query_preparer = QueryPreparer(
            runner=runner,
            normalizer=self._normalizer,
            pack_normalizers=self._pack_normalizers,
            max_query_length=max_query_length,
            default_context=_DEFAULT_CONTEXT,
        )
        self._code_lookup = CodeLookup(runner=runner)
        self._containment_api = ContainmentAPI(runner=runner)
        self._resolve_flow = ResolveFlow(self)

        self._suggest_flow = SuggestFlow(
            runner=runner,
            query_preparer=self._query_preparer,
            max_query_length=max_query_length,
        )

        reset_in_forked_child(self)
        if warm:
            self._start_background_warmup()

    def _bind_catalogue(
        self,
        opened: OpenedCatalogue,
        *,
        runner: MultiPackRunner,
        options: OpenOptions,
    ) -> None:
        """Take over what the loader opened. The loader calls this once.

        The caller gets the resolver only afterwards, so an error here stops the
        opening.
        """
        compiled = opened.compiled
        assert compiled is not None
        self._opened = opened
        methods: dict[str, tuple[str, ...]] = {}
        with ExitStack() as undo:
            if compiled.custom:
                capabilities = self._use_capabilities(compiled.custom, runner)
                undo.callback(capabilities.close)
                for method in capabilities.methods():
                    methods[method.name] = (*methods.get(method.name, ()), method.kind)
            self._profile = compiled.profile_for(
                opened.packs,
                settings=self._profile_settings(),
                methods=methods,
            )
            self._context_checks.warn_unknown(
                {kind for _, kind in self._preferred_types},
                "PreferTypes",
                of_domains=False,
            )
            # A subclass can change the other settings in its constructor.
            self._options = replace(
                self._options, trace=options.trace, capabilities=options.capabilities
            )
            undo.pop_all()

    def _use_capabilities(
        self, declared: tuple[BoundCapability, ...], runner: MultiPackRunner
    ) -> "OpenCapabilities":
        """Open the *declared* capabilities and ask them in resolve()."""
        from resolvekit._core.api.loading.capabilities import OpenCapabilities
        from resolvekit._core.api.query.capabilities import CapabilityStep

        self._open_capabilities = OpenCapabilities(self, declared)
        self._resolve_flow.capabilities = CapabilityStep(
            self._open_capabilities.methods,
            runner=runner,
            code_lookup=self._code_lookup,
            query_preparer=self._query_preparer,
            prefer_group=apply_group_preference_tiebreak,
            is_blocked=self._resolve_flow.names_nothing,
            matching_options=self._resolve_flow.matching_options,
            overrides=any(bound.capability.overrides_stored for bound in declared),
        )
        self._suggest_flow.capabilities = self._resolve_flow.capabilities
        return self._open_capabilities

    def _reset_after_fork(self) -> None:
        # Only the forking thread survives, so inherited locks may never be
        # released and other threads' operations will never finish.
        self._call_lock = threading.Lock()
        self._warm_lock = threading.RLock()
        self._active_calls = 0
        if self._query_cache is not None:
            self._query_cache.reset_after_fork()
        if self._open_capabilities is not None:
            self._open_capabilities.reset_after_fork()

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
        New queries raise ResolverClosedError as soon as close is requested. An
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
        for reader in self._opened.readers:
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
            if (module := sys.modules.get(f"resolvekit._core.parse.{name}"))
        ]
        try:
            for pack_id in self._runner.available_packs:
                with contextlib.suppress(ValueError):
                    store = self._runner.store_for_domain(pack_id)
                    for module in caches:
                        module.invalidate(store)
        finally:
            # A capability can read the stores while it closes.
            opened = self._open_capabilities
            with self._leases, self._runner_closing():
                if opened is not None:
                    opened.close()

    @contextmanager
    def _runner_closing(self) -> "Iterator[None]":
        try:
            yield
        finally:
            self._runner.close()

    def _retain_directory(self, directory: SharedDirectory) -> None:
        # Store iterators can outlive close(). The last pool to drain owns cleanup.
        for reader in self._opened.readers:
            reader.on_drained(directory.acquire())
        if not self._opened.readers:
            # An injected runner exposes no pools, so close() frees the files.
            self._leases.callback(directory.acquire())
        self._directories.append(directory)

    def warm(self) -> None:
        """Open the index of names now, and wait until it is ready.

        The first process that needs the index builds it and keeps it in the
        cache directory. Several threads can call this, also while the background
        warm-up runs. Useful for servers and batch jobs that have to be ready
        before the first request.

        Note: constructing a Resolver with the default ``warm=True`` already
        starts a background warm-up; call this method when you need to block
        until that warm-up is complete.
        """
        runner_warm = getattr(self._runner, "warm", None)
        if callable(runner_warm):
            self._warm_runner(runner_warm)

    def _warm_runner(self, runner_warm: Callable[[], None]) -> None:
        # The built-in runner locks per source, so an explicit warm() can overtake
        # the background one. Other backends never get overlapping calls.
        overlaps = getattr(runner_warm, "__func__", None) is MultiPackRunner.warm
        with Operation(self), nullcontext() if overlaps else self._warm_lock:
            runner_warm()

    def __reduce_ex__(self, protocol: SupportsIndex) -> NoReturn:
        raise TypeError(
            "a Resolver holds database connections and cannot be pickled or copied; "
            "open it in each worker process, or pass the path of a bundle and open "
            "that with Resolver.from_bundle(path)"
        )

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
        from resolvekit._core.api.diagnostics import _DiagnosticsNamespace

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
        failed: list[ResolutionResult] | None = None,
    ) -> list[CandidateSummary]:
        """Search for ``diagnostics.search`` and ``snap``."""
        from resolvekit._core.api.search.ranked import ranked_search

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
            failed=failed,
        )

    def _resolve_one(
        self,
        text: str,
        *,
        context: ResolutionContext | None,
        deadline: float | None = None,
        capability_answers: "RowAnswers | None" = None,
        built: ResolutionResult | None = None,
    ) -> ResolutionResult:
        """Link a detected mention within its owning document operation."""
        return self._resolve_flow.resolve_row(
            text,
            context=context,
            deadline=deadline,
            capability_answers=capability_answers,
            built=built,
            **self._match_rules(None, UNSET),
        )

    def _parse_policy_for(self, pack_id: str) -> "ParsePolicy":
        from resolvekit._core.registry.parsing import _resolve_parse_policy

        get_pack = getattr(self._runner, "_pack_definition", None)
        pack = get_pack(pack_id) if callable(get_pack) else None
        return _resolve_parse_policy(pack_id, self._pack_normalizers.get(pack_id), pack)

    @property
    def domains(self) -> list[str]:
        """Return sorted list of available domain pack IDs."""
        return sorted(self._runner.available_packs)

    @property
    def info(self) -> "ResolverInfo":
        """Structured information about this resolver's configuration.

        Returns:
            :class:`~resolvekit.types.ResolverInfo` instance.
        """
        from resolvekit import __version__
        from resolvekit._core.api.info import build_resolver_info
        from resolvekit._core.api.modules import modules as _list_modules

        cache_info = self._query_cache.info() if self._query_cache is not None else None
        try:
            modules_catalog = tuple(_list_modules())
        except Exception:
            modules_catalog = ()

        return build_resolver_info(
            domains=tuple(self.domains),
            max_query_length=self._max_query_length,
            closed=self._closed,
            resolvekit_version=__version__,
            packs=self._selection.packs,
            data_version=self._summary_data_version(),
            cache_info=cache_info,
            modules_catalog=modules_catalog,
        )

    @overload
    def entities(
        self,
        entity_type: str | list[str],
        *,
        as_of: date | str | None = None,
        to: None = None,
    ) -> list[EntityRecord]: ...
    @overload
    def entities(
        self,
        entity_type: str | list[str],
        *,
        as_of: date | str | None = None,
        to: _TextTarget | _BundledCodeSystem,
    ) -> list[str | None]: ...
    @overload
    def entities(
        self,
        entity_type: str | list[str],
        *,
        as_of: date | str | None = None,
        to: str,
    ) -> list[str | int | float | bool | None]: ...
    def entities(
        self,
        entity_type: str | list[str],
        *,
        as_of: date | str | None = None,
        to: str | None = None,
    ) -> list[EntityRecord] | list[str | None] | list[str | int | float | bool | None]:
        """Return the entities of a type, sorted by ID.

        ``within()`` lists those inside a region or a group.

        Args:
            entity_type: One type or a list of them, such as ``"geo.country"``, with
                their subtypes. The name of a domain, such as ``"org"``, stands for its
                types, as in ``entity_types`` of a context.
                ``available_entity_types()`` has all of them. A resolver built from your
                own runner needs full types. A place that one module has as a city and
                another as an administrative area is listed for both types. A type that no loaded module has matches nothing, with a
                ``ResolvekitWarning``.
            as_of: The day on which the entities are valid. None means today, so
                Czechoslovakia is listed only for an earlier day.
            to: Output to return, such as ``"iso3"`` or ``"name"``. None returns
                records.

        Returns:
            Records, or one value for each entity, in the same order. The value is None
            where an entity has none.

        Raises:
            UnknownOutputError: *to* is unknown or a list.
            ValueError: *entity_type* is empty, blank or a name that has changed.
            TypeError: *entity_type* is not a string or a collection of strings.
            ResolverClosedError: Resolver is closed.

        Examples:
            >>> r.entities("geo.country", to="iso3")
            >>> r.entities(["org.institution", "geo.organization"], to="name")
        """
        with Operation(self):
            target = None if to is None else self._scalar_target(to)
            kinds = check_entity_types(entity_type, argument="entity_type")
            self._context_checks.warn_unknown(kinds, "entity_type")
            if isinstance(self._runner, MultiPackRunner):
                kinds = self._runner.with_shared_types(kinds)
            day = coerce_as_of(as_of) or date.today()
            # A runner of the caller declares only prefixes, so *kinds* are read too.
            types = [
                one
                for one in sorted(self.available_entity_types() | kinds)
                if has_type(one, kinds)
            ]
            # If several domains have the ID, the first by name with a valid record
            # gives it.
            found: dict[str, EntityRecord] = {}
            for pack_id in sorted(self._runner.available_packs):
                store = self._runner.store_for_domain(pack_id)
                listed = [r for one in types for r in store.list_entities_by_type(one)]
                others = store.ids_with_other_type(None, kinds)
                for record in (*listed, *store.bulk_get_entities([*others]).values()):
                    if dates_note(record, day) is None:
                        found.setdefault(record.entity_id, record)
            records = [found[entity_id] for entity_id in sorted(found)]
            if target is None:
                return records
            return cast(
                "list[_ScalarOutput]", [read_target(one, target) for one in records]
            )

    def available_entity_types(self) -> frozenset[str]:
        """Return the fine-grained entity types of the loaded records.

        Returns dotted types such as ``"geo.country"``, which is what
        ``ResolutionContext(entity_types=...)`` accepts and
        :func:`resolvekit.modules` reports.

        The types are read from the loaded records. A resolver built from your own
        runner gives the prefixes that the runner declares.

        Raises:
            ResolverClosedError: If the resolver has been closed.
        """
        with Operation(self):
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
            self._context_checks.warn_unknown(
                {kind for _, kind in options["policy"].preferred},
                "prefer_types",
                of_domains=False,
            )
        return options

    @cached_property
    def _preferred_types(self) -> frozenset[tuple[str, str]]:
        """The types that ``PreferTypes`` selects, each with its domain."""
        if self._opened.compiled is None:
            return frozenset()
        return self._opened.compiled.preferred_types

    @cached_property
    def _full_entity_types(self) -> frozenset[str] | None:
        """The entity types in the loaded data. None for an injected runner."""
        if not self._opened.readers:
            return None
        return frozenset().union(
            *(reader.entity_types() for reader in self._opened.readers)
        )

    def code_systems(self) -> frozenset[str]:
        """Return all code system names known to loaded packs."""
        return self._runner.available_code_systems

    def _attribute_names(self) -> frozenset[str]:
        """Return all attribute names in the loaded data.

        The first call reads every entity's attributes, so callers ask only
        about a name that they have not found elsewhere.
        """
        return self._runner.available_attributes

    def _name_languages(self) -> frozenset[str] | None:
        """Return the languages of the loaded names. None for an injected runner."""
        runner = self._runner
        return runner.name_languages if isinstance(runner, MultiPackRunner) else None

    @cached_property
    def _declared_names(self) -> frozenset[str]:
        """Return the code systems, and the columns that users' records declared.

        A declared column without any value has no trace in the stored records.
        """
        return self.code_systems().union(
            *(pack.metadata.declared_outputs for pack in self._selection.packs)
        )

    def _compile_output(self, output: str | list[str], on_no_value: str) -> OutputSpec:
        """Compile an output chain against the names in the loaded data."""
        return compile_output_spec(
            output,
            on_no_value,
            known_names=self._declared_names,
            known_attributes=self._attribute_names,
            known_languages=self._name_languages,
        )

    def _output_target(
        self, to: str | list[str] | type[EntityRecord]
    ) -> OutputSpec | OutputTarget | type[EntityRecord]:
        """Check an output against the loaded data, and compile it.

        Callers use it before the lookup, so that a wrong name raises the same error
        whether or not something matches.

        Raises:
            UnknownOutputError: When nothing loaded has an output of this name, or a
                ``name:`` token is malformed.
            TypeError: When *to* is of an unsupported type.
        """
        if isinstance(to, list):
            return self._compile_output(to, "auto")
        validate_pivot_target(to)
        if not isinstance(to, str):
            return to
        return compile_target(
            to,
            known_names=self._declared_names,
            known_attributes=self._attribute_names,
            known_languages=self._name_languages,
        )

    def _scalar_target(self, to: str) -> OutputTarget:
        """Compile an output of ``related()``, ``within()`` or a group.

        Raises:
            UnknownOutputError: As in :meth:`_output_target`, and for an output that
                is a list.
        """
        if not isinstance(to, str):
            raise TypeError(f"to= must be a string or None; got {type(to).__name__}")
        if to == "aliases":
            raise list_output_error(to)
        return cast(OutputTarget, self._output_target(to))

    def names(
        self, *, domain: str | list[str] | None = None
    ) -> Iterator[tuple[str, str]]:
        """Iterate over the stored names, as written, with their entity IDs.

        Use it to build an index of names for a :class:`Capability`, or to compare the
        loaded names with another list. An entity has one pair for each of its
        names. The order is not specified, and a pair can occur more than once.

        Args:
            domain: Restrict the names to these domains. ``None`` (default) covers
                every loaded domain.

        Returns:
            An iterator over ``(name, entity_id)``. Read it before closing the
            resolver. You can query the resolver while you read it.

        Raises:
            ResolverClosedError: If the resolver has been closed.
            UnknownDomainError: If ``domain`` names a domain that is not loaded.
            ValueError: If ``domain`` is an empty list or has a dotted name.
        """
        with Operation(self):
            domains = _normalize_domain(domain)
            self._query_preparer.validate_domains(domains)
            packs, context = scoped(self._runner, domains, ResolutionContext())
            return self._names_in(packs or self._runner.available_packs, context)

    def _names_in(
        self, packs: Iterable[str], context: ResolutionContext
    ) -> Iterator[tuple[str, str]]:
        """Iterate over the names of the types that *context* has for each pack."""
        stores = [
            (self._runner.store_for_domain(pack), context._types_in(pack))
            for pack in sorted(packs)
        ]
        return (
            (value, entity_id)
            for store, kinds in stores
            for _, entity_id, _, value in cast(
                "Iterator[tuple[str, str, str, str]]",
                store.iter_names(entity_type_prefixes=kinds, with_name_meta=True),
            )
        )

    @cached_property
    def _context_checks(self) -> ContextChecks:
        return ContextChecks(self)

    @cached_property
    def _group_finder(self) -> "GroupFinder":
        from resolvekit._core.api.groups import GroupFinder

        return GroupFinder(self)

    def group(
        self,
        name: str,
        *,
        source: str | None = None,
        as_of: date | str | None = None,
    ) -> "Group":
        """Return one publisher's definition of a group, with its members.

        A name must match exactly, apart from case, spaces, "the" and words for
        members, as in "the EU", "members of ASEAN" and "G 7". Any name that the loaded
        packs store for the group works too, and the entity ID of a region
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
                as "EU28", ignores the date with a ``ResolvekitWarning``.

        Raises:
            GroupNotFoundError: If no group has the name, or none in the source.
            AmbiguousGroupError: If several groups have the name. The message has the
                call for each.
            UnknownGroupSourceError: If no publisher or list has the source's name.
            GroupCoverageError: If the list does not go back to ``as_of``.
            ValueError: If ``as_of`` is a year, a month or no valid date.
            ResolverClosedError: If the resolver has been closed.
        """
        with Operation(self):
            return self._group_finder.group(
                name, source=source, as_of=coerce_as_of(as_of, of_groups=True)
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
                to the date are left out, with a ``ResolvekitWarning``.
            reuse: What the terms of the source must allow. ``"open"`` is any use,
                including commercial use, with credit at most. ``"restricted"`` asks
                for permission for some use. ``"unstated"`` means that the source gives
                no terms. Groups in your own data have no terms, so they are left out.
                With ``name`` or ``source``, a ``ResolvekitWarning`` names each list that is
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
            ResolverClosedError: If the resolver has been closed.
        """
        with Operation(self):
            return self._group_finder.groups(
                name,
                source=source,
                member=member,
                as_of=coerce_as_of(as_of, of_groups=True),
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
        member of the list has too in your own data. In the World Bank's lists, "YUG"
        and "SUN" mean the country that the list had on the date.

        One ``ResolvekitWarning`` counts the rows that have no group because the value was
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
            and name kept. A pandas column has NaN, or ``pandas.NA`` before pandas 3,
            where other shapes have None.

        Raises:
            UnknownGroupSourceError: If no publisher or list has the source's name.
            GroupCoverageError: If one date is given and the list starts after it. In
                a column, such rows have no group, with a warning.
            ValueError: If the source has several lists, or a list that has a country
                in two groups. If a value is a number and ``from_system`` is not
                given. If ``as_of`` is a year, a month, a week, no date, or a column of
                another length.
            TypeError: If ``as_of`` holds something else, such as a pandas ``Period``.
            UnknownCodeSystemError: If no loaded pack has the code system.
            ResolverClosedError: If the resolver has been closed.
        """
        with Operation(self):
            return self._group_finder.group_of(
                values, source=source, as_of=as_of, from_system=from_system
            )

    if not TYPE_CHECKING:
        # Hidden from type checkers, which would accept every name because of it.
        def __getattr__(self, name: str) -> object:
            if name in _REMOVED_NAMES and not hasattr(type(self), name):
                raise AttributeError(
                    f"Resolver.{name} is removed; {_REMOVED_NAMES[name]}"
                )
            # Raises the usual error, or the one that a property raised.
            return object.__getattribute__(self, name)

    def __repr__(self) -> str:
        domains = self.domains
        state = "closed" if self._closed else "open"
        data_version = self._summary_data_version()
        return (
            f"Resolver(domains={domains}, "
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
        if self._opened.compiled is None:
            raise ValueError("An injected runner has no declared capabilities")
        return self._options.capabilities or (DefaultMatching(),)

    def _profile_settings(self) -> ResolverSettings:
        """Describe the open options."""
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
            max_query_length=options.max_query_length,
            default_timeout=options.default_timeout,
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
        from resolvekit._core.catalogue import Snapshot

        return Snapshot.capture(self)

    def fingerprint(self) -> str:
        """Verify and identify the effective catalogue, policies and implementation.

        This may read catalogue files. A fingerprint identifies data without
        retaining a copy, and raises FingerprintError for unverifiable inputs. A
        capability of your own is one of those unless its class has a ``version``.
        """
        from resolvekit._core.catalogue import fingerprint

        return fingerprint(self)

    def variant(self, *, capabilities: Sequence[Capability]) -> "Resolver":
        """Open an independent resolver on the same ordered catalogue.

        The sequence replaces the current selection. Use
        ``[*resolver.capabilities, extra]`` to keep the current declarations.
        Close the returned resolver explicitly or use it as a context manager.
        """
        with Operation(self), self._reserve_files():
            if not self._selection.bases or self._opened.compiled is None:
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
        capability_types: Sequence[type[Capability]] = (),
    ) -> "Resolver":
        """Open an exported, verified catalogue locally without discovery.

        The bundle is read where it is, and a later change to it does not reach the
        answers. ``fingerprint``, ``snapshot``, ``augment`` and ``variant`` read its
        files again. One larger than 64 MB is copied to the temporary directory.

        Args:
            path: Directory written by ``Snapshot.export()``.
            strict: Refuse a bundle exported from a different runtime. By
                default, a ``ResolvekitWarning`` lists what differs: Python, SQLite,
                dependency or package versions, or code the bundle uses.
            capability_types: The classes of the exported resolver's own
                capabilities, because a bundle holds their settings but not their
                code.

        Raises:
            CapabilityBindingError: If a class is missing, or it differs from the
                exported one, for example in its version.
            BundleError: If the data files differ from those exported, the bundle
                is otherwise invalid, or ``strict`` is set and the runtime differs.
        """
        from resolvekit._core.catalogue import open_bundle

        return open_bundle(
            cls,
            path,
            strict=strict,
            capability_types=capability_types,
        )

    @overload
    @classmethod
    def from_spec(
        cls,
        spec: ResolverSpec | Mapping[str, object],
        *,
        inputs: Mapping[str, object] | None = None,
        capability_types: Sequence[type[Capability]] = (),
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
        capability_types: Sequence[type[Capability]] = (),
        trace: bool | TraceSink | None = None,
        normalizer: TextNormalizer | None = None,
        sqlite_tuning: SQLiteTuning | None = None,
        sentinel_blocklist: SentinelBlocklist | None | _Unset = UNSET,
        return_report: Literal[True],
    ) -> "dict[str, AugmentResult]": ...

    @classmethod
    @refuse_arguments(**REMOVED_OPTIONS)
    def from_spec(
        cls,
        spec: ResolverSpec | Mapping[str, object],
        *,
        inputs: Mapping[str, object] | None = None,
        capability_types: Sequence[type[Capability]] = (),
        trace: bool | TraceSink | None = None,
        normalizer: TextNormalizer | None = None,
        sqlite_tuning: SQLiteTuning | None = None,
        sentinel_blocklist: SentinelBlocklist | None | _Unset = UNSET,
        return_report: bool = False,
    ) -> "Resolver | dict[str, AugmentResult]":
        """Open a resolver from validated configuration or a mapping.

        ``inputs`` supplies the table of each record source and overlay, by name.
        ``capability_types`` supplies the classes of your own capabilities that the
        recipe names, because a recipe holds their settings but not their code.
        ``trace`` and ``sentinel_blocklist`` override the spec's settings when
        supplied. ``sentinel_blocklist=None`` disables the blocklist. Pass a custom
        ``normalizer`` or ``sqlite_tuning`` here, because a recipe holds neither.
        The returned resolver owns its stores and supports context management. A
        recipe without overlays opens through ``from_datapacks()``, so a subclass
        that overrides ``auto()``, ``from_modules()`` or ``from_records()`` does not
        change how a recipe opens.

        ``return_report=True`` returns an :class:`AugmentResult` for each overlay,
        by input name. All of them hold the same opened resolver.

        Warns:
            ResolvekitWarning: If a record table has no ID column, or if no row of an
                overlay table was linked or added.

        Raises:
            ValueError: If ``return_report`` is set and the recipe has no overlays.
            CapabilityBindingError: If the class of a capability is missing, or it
                differs from the saved one, for example in its version.
            ValueError: If ``inputs`` does not name the recipe's tables.
            ValueError: If the recipe has overlays and its sources hold several
                domains.
            ValueError: If the recipe has overlays and this class overrides
                ``from_datapacks`` or ``augment``. Open the base and call
                ``augment()`` for each layer instead.
        """
        spec = ResolverSpec.model_validate(spec)
        if return_report and not spec.overlays:
            raise ValueError("return_report=True requires a recipe with overlays")
        options = OpenOptions(
            trace=spec.trace if trace is None else trace,
            normalizer=normalizer,
            max_query_length=spec.max_query_length,
            cache_size=spec.cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=spec.default_timeout,
            sentinel_blocklist=spec.sentinel_blocklist
            if isinstance(sentinel_blocklist, _Unset)
            else sentinel_blocklist,
            warm=spec.warm,
            capabilities=restore_capabilities(
                spec.capabilities, capability_classes(capability_types)
            ),
        )

        from resolvekit._core.api._spec_inputs import open_recipe
        from resolvekit._core.byod.result import overlay_report

        resolver, outcomes = open_recipe(cls, spec, inputs, options)
        if not return_report:
            return resolver
        return {
            name: overlay_report(resolver, outcome)
            for name, outcome in outcomes.items()
        }

    @classmethod
    @refuse_arguments(
        **REMOVED_OPTIONS
        | {"domains": "list only the wanted paths in datapack_paths=[...]"}
    )
    def from_datapacks(
        cls,
        *,
        datapack_paths: list[str | Path],
        trace: bool | TraceSink = False,
        normalizer: TextNormalizer | None = None,
        max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
        cache_size: int = DEFAULT_CACHE_SIZE,
        sqlite_tuning: SQLiteTuning | None = None,
        default_timeout: float | None = None,
        capabilities: Sequence[Capability] | _Unset = UNSET,
        sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
        warm: bool = True,
    ) -> "Resolver":
        """Create resolver from one or more explicit datapack filesystem paths.

        Args:
            datapack_paths: Paths to DataPack directories (with metadata.json).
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
            warm: Start a background index warm-up on construction (see
                ``Resolver.__init__`` for full docs).

        Returns:
            Configured Resolver instance
        """
        return _build_resolver_from_paths(
            cls=cls,
            datapack_paths=datapack_paths,
            trace=trace,
            normalizer=normalizer,
            max_query_length=max_query_length,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            **_matching_options(capabilities),
            sentinel_blocklist=sentinel_blocklist,
            warm=warm,
        )

    @classmethod
    @refuse_arguments(
        **REMOVED_OPTIONS
        | {
            "domains": "list only the wanted modules in module_ids=[...], or use "
            "Resolver.auto(domains=[...])"
        }
    )
    def from_modules(
        cls,
        *,
        module_ids: list[str] | None = None,
        trace: bool | TraceSink = False,
        normalizer: TextNormalizer | None = None,
        max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
        cache_size: int = DEFAULT_CACHE_SIZE,
        sqlite_tuning: SQLiteTuning | None = None,
        default_timeout: float | None = None,
        capabilities: Sequence[Capability] | _Unset = UNSET,
        sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
        warm: bool = True,
    ) -> "Resolver":
        """Create resolver from installed or explicitly registered modules.

        Args:
            module_ids: Specific module IDs to load (e.g. ``["geo.countries"]``).
                Authoritative: the load set is exactly these modules. Declared
                ``module_dependencies`` are advisory cross-references and are
                NOT auto-loaded. Name every module you want (e.g.
                ``["geo.cities", "geo.countries"]`` for city resolution backed
                by country context). The load set therefore depends only on this
                argument, never on which packs happen to be cached or shipped,
                so resolution is identical on a dev box and a lean deployment.
                Bundled modules load in manifest order, then third-party modules
                in module ID order, regardless of the order given.
                Overlay base modules are the one exception (an overlay is not a
                standalone dataset, so its base is always pulled in). Pass
                ``None`` to load the same modules as ``auto()``.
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
            warm: Start a background index warm-up on construction (see
                ``Resolver.__init__`` for full docs).

        Returns:
            Configured Resolver instance
        """
        matching = _matching_options(capabilities)
        module_paths = _resolve_requested_module_paths(module_ids)
        return _build_resolver_from_paths(
            cls=cls,
            datapack_paths=list(module_paths.values()),
            trace=trace,
            normalizer=normalizer,
            max_query_length=max_query_length,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            **matching,
            sentinel_blocklist=sentinel_blocklist,
            warm=warm,
        )

    @classmethod
    @refuse_arguments(**REMOVED_OPTIONS)
    def auto(
        cls,
        *,
        domains: list[str] | None = None,
        trace: bool | TraceSink = False,
        normalizer: TextNormalizer | None = None,
        max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
        cache_size: int = DEFAULT_CACHE_SIZE,
        sqlite_tuning: SQLiteTuning | None = None,
        default_timeout: float | None = None,
        capabilities: Sequence[Capability] | _Unset = UNSET,
        sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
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
            warm: Start a background index warm-up on construction (see
                ``Resolver.__init__`` for full docs).

        Returns:
            Configured Resolver instance
        """
        options = _ResolverLoadOptions(
            trace=trace,
            normalizer=normalizer,
            max_query_length=max_query_length,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            **_matching_options(capabilities),
            sentinel_blocklist=sentinel_blocklist,
            warm=warm,
        )

        if domains is not None:
            from resolvekit._core.api.loading.module_catalog import _auto_domain_paths

            return cls.from_datapacks(
                datapack_paths=_auto_domain_paths(domains), **options
            )
        return cls.from_modules(**options)

    # The lite() preset. The admin and city modules are left out to keep start-up
    # time and memory small.
    _LITE_GEO_MODULE_IDS: tuple[str, ...] = (
        "geo.countries",
        "geo.regions",
        "geo.continents",
        "geo.continental_unions",
    )

    @classmethod
    @refuse_arguments(**REMOVED_OPTIONS)
    def lite(
        cls,
        *,
        module_ids: list[str] | None = None,
        trace: bool | TraceSink = False,
        normalizer: TextNormalizer | None = None,
        max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
        cache_size: int = DEFAULT_CACHE_SIZE,
        sqlite_tuning: SQLiteTuning | None = None,
        default_timeout: float | None = None,
        capabilities: Sequence[Capability] | _Unset = UNSET,
        sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
        warm: bool = True,
    ) -> "Resolver":
        """Create a resolver from a small module set, to save memory and start-up time.

        Loads only country-level geo modules by default
        (``geo.countries``, ``geo.regions``, ``geo.continents``,
        ``geo.continental_unions``).  This skips the large admin and cities
        dictionaries, reducing cold-start time and RSS compared with
        :meth:`auto`.

        The background warm-up opens the index of names of these modules.
        With ``warm=False``, the first query opens it.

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
            warm: Start a background index warm-up on construction (see
                ``Resolver.__init__`` for full docs).

        Returns:
            Configured Resolver instance
        """
        matching = _matching_options(capabilities)
        ids = (
            list(module_ids)
            if module_ids is not None
            else list(cls._LITE_GEO_MODULE_IDS)
        )
        return cls.from_modules(
            module_ids=ids,
            trace=trace,
            normalizer=normalizer,
            max_query_length=max_query_length,
            cache_size=cache_size,
            sqlite_tuning=sqlite_tuning,
            default_timeout=default_timeout,
            **matching,
            sentinel_blocklist=sentinel_blocklist,
            warm=warm,
        )

    @refuse_code_arguments
    def entity(
        self,
        text_or_id: _LookupText | None,
        *,
        domain: str | list[str] | None = None,
        from_system: str | None = None,
    ) -> EntityRecord | None:
        """Look up a fully hydrated entity by text, ID, or code.

        Resolution order:
        1. If ``from_system`` is set, look up ``text_or_id`` as a code in that
           system.
        2. Else if ``text_or_id`` looks like an entity ID
           (e.g. ``"country/USA"``), look up that exact ID. If there is none,
           a text with a slash must be the exact name or code of an entity, such as
           ``"MINEFI/NATEXIS"``.
        3. Else resolve ``text_or_id`` as free text and return the entity. If the
           text is ambiguous and is the ID of one candidate, such as the retired
           ID ``"OSCE"``, return that one.

        With ``from_system``, the entity is the one that :meth:`resolve` finds for
        the same code. ``PreferTypes`` breaks no ties here.

        Ambiguous matches raise :class:`AmbiguousResolutionError` from every
        path, code lookup and free text alike. No path returns ``None`` for an
        ambiguous match.

        Args:
            text_or_id: Entity text, ID or code (e.g. ``"United States"``,
                ``"country/USA"`` or ``"US"``). A number is read as in
                :meth:`resolve`. ``None`` and blank text match nothing.
            domain: Optional domain filter. A record from another domain is not
                returned.
            from_system: Match only this exact code system, such as ``"iso2"`` or
                ``"wikidata"``.

        Returns:
            EntityRecord if found, None otherwise.

        Raises:
            TypeError: If ``text_or_id`` is neither text nor a number.
            UnknownCodeSystemError: If no loaded pack has ``from_system``. A code
                that matches nothing returns ``None``.
            UnknownDomainError: If ``domain`` names a domain that is not loaded.
            ValueError: If ``domain`` is an empty list.
            AmbiguousResolutionError: If the lookup matches multiple entities.
            ResolutionError: If the lookup of a text or code failed, for example
                because a capability raised an error.
            ResolverClosedError: If the resolver has been closed.
        """
        with Operation(self):
            from resolvekit._core.api.entities.lookup import _entity_dispatch

            return _entity_dispatch(
                resolver=self,
                text_or_id=text_or_id,
                domain=domain,
                from_system=from_system,
            )

    def _resolve_entity_arg(self, entity_or_id: "str | EntityRecord") -> EntityRecord:
        """Resolve the source of a relation by exact ID or name."""
        return resolve_exact_reference(
            entity_or_id, runner=self._runner, normalize=self._name_key
        )

    def _name_key(self, text: str, pack_id: str) -> str:
        """Return the key *pack_id* stores for the name *text*."""
        return self._normalize(text, pack_id).normalized

    @overload
    def related(
        self,
        entity_or_id: "str | EntityRecord",
        *,
        relation: str | None = None,
        as_of: date | str | None = None,
        to: None = None,
    ) -> list[EntityRecord]: ...
    @overload
    def related(
        self,
        entity_or_id: "str | EntityRecord",
        *,
        relation: str | None = None,
        as_of: date | str | None = None,
        to: _TextTarget | _BundledCodeSystem,
    ) -> list[str | None]: ...
    @overload
    def related(
        self,
        entity_or_id: "str | EntityRecord",
        *,
        relation: str | None = None,
        as_of: date | str | None = None,
        to: str,
    ) -> list[_ScalarOutput]: ...
    def related(
        self,
        entity_or_id: "str | EntityRecord",
        *,
        relation: str | None = None,
        as_of: date | str | None = None,
        to: str | None = None,
    ) -> list[EntityRecord] | list[str | None] | list[_ScalarOutput]:
        """Return resolved related entities for *entity_or_id*, deduped, in edge order.

        Resolves the input deterministically (EntityRecord used directly; a
        string is matched by exact entity ID then exact name or alias, without
        fuzzy matching). Names ignore case and follow each pack's
        normalization. For each relation edge (optionally filtered by
        *relation* and *as_of*), looks up
        the target via exact entity-ID lookup; unresolvable targets are
        omitted. With *to* set, each resolved entity is pivoted via
        ``EntityRecord.to(to)`` and the method returns those code/attribute
        values instead.

        Unlike ``entity()``, this method is deterministic-only and never falls
        back to fuzzy resolution. Unlike ``group()``, ``as_of=None``
        returns all edges regardless of date (not today's default).

        Args:
            entity_or_id: An EntityRecord, an entity ID string (e.g.
                ``"country/FRA"`` or ``"EuropeanUnion"``), or an exact
                canonical name/alias string (e.g. ``"France"``).
            relation: When given, only follow edges of this type (e.g.
                ``"contained_in"``).  ``None`` follows all edge types.  A
                type that no loaded module has matches nothing, with a
                ``ResolvekitWarning``.
            as_of: When given, only edges whose validity window includes this
                date are considered (half-open ``[valid_from, valid_until)``).
                ``None`` returns all edges regardless of date.  Accepts a
                ``datetime.date`` or an ISO-8601 string (``"2020-01-01"``).
            to: When given, pivot each resolved entity via
                ``EntityRecord.to(to)`` and return code/attribute strings
                instead of EntityRecord objects.  Must be a scalar code system
                or attribute (e.g. ``"iso3"``); raises ``UnknownOutputError``
                for unknown or non-scalar pivots (e.g. ``"aliases"``).

        Returns:
            ``list[EntityRecord]`` when *to* is ``None``;
            a list of values when *to* is set, attributes in their stored type.

        Raises:
            EntityNotFoundError: String *entity_or_id* matches no entity.
            AmbiguousResolutionError: String *entity_or_id* matches >1 entity.
            UnknownOutputError: *to* is unknown or a list.
            ResolverClosedError: Resolver is closed.
        """

        with Operation(self):
            target = None if to is None else self._scalar_target(to)

            entity = self._resolve_entity_arg(entity_or_id)

            as_of_date = coerce_as_of(as_of)
            records = related_entities(
                entity, runner=self._runner, relation=relation, as_of=as_of_date
            )
            if relation is not None and not records:
                self._context_checks.warn_unknown_relation(relation)
            if target is None:
                return records

            return cast(
                "list[_ScalarOutput]", [read_target(one, target) for one in records]
            )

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
                hierarchy_types=HIERARCHY_TYPES,
                own=self._group_finder.own_records(container),
            ),
        )

    @overload
    def within(
        self,
        container: "str | EntityRecord | Group",
        *,
        entity_type: str | list[str] | None = None,
        recursive: bool = True,
        max_depth: int | None = None,
        as_of: date | str | None = None,
        to: None = None,
    ) -> list[EntityRecord]: ...
    @overload
    def within(
        self,
        container: "str | EntityRecord | Group",
        *,
        entity_type: str | list[str] | None = None,
        recursive: bool = True,
        max_depth: int | None = None,
        as_of: date | str | None = None,
        to: _TextTarget | _BundledCodeSystem,
    ) -> list[str | None]: ...
    @overload
    def within(
        self,
        container: "str | EntityRecord | Group",
        *,
        entity_type: str | list[str] | None = None,
        recursive: bool = True,
        max_depth: int | None = None,
        as_of: date | str | None = None,
        to: str,
    ) -> list[_ScalarOutput]: ...
    def within(
        self,
        container: "str | EntityRecord | Group",
        *,
        entity_type: str | list[str] | None = None,
        recursive: bool = True,
        max_depth: int | None = None,
        as_of: date | str | None = None,
        to: str | None = None,
    ) -> list[EntityRecord] | list[str | None] | list[_ScalarOutput]:
        """Return entities geographically contained in *container*, recursively.

        Reverse-walks ``contained_in`` edges from the resolved container with a
        visited-set (the geographic graph is a DAG, in which the Americas contain
        South America).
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

        ``within("Africa", entity_type="geo.subregion")`` returns the six African
        sub-regions of UN M.49 (Western/Eastern/Northern/Middle/Southern Africa,
        Sub-Saharan Africa). ``"geo.region"`` is the type of other areas in published
        statistics, few of which have a link to a region. To fetch a specific sub-region node (e.g.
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
                ``"geo.subregion"`` for UN M.49 sub-regions). Intermediate
                regions are traversed regardless. A territory is within its sovereign's country but
                does not inherit that country's regions, unions or statistical
                groups. ``within("EU", entity_type="geo.country")`` returns the
                27 member states.
                Accepts a single string or a list of strings, each a full type or
                the name of a domain. A type that no loaded module has matches
                nothing, with a ``ResolvekitWarning``.
            recursive: Walk transitively (default). False gives direct children only.
            max_depth: Bound the descent in hops (1 = direct children). None =
                unbounded.
            as_of: Half-open [valid_from, valid_until) filter. Defaults to
                today. Accepts a ``datetime.date`` or an ISO-8601 string
                (``"2020-01-01"``). The members of a group are those on this
                date. A ``Group`` keeps its own date when this is None.
            to: Scalar pivot (e.g. "iso3"); returns values (None where
                absent) instead of EntityRecords.

        Returns:
            ``list[EntityRecord]`` when *to* is None; a list of values when
            *to* is set, attributes in their stored type.

        Raises:
            EntityNotFoundError: *container* matches no entity.
            AmbiguousResolutionError: *container* matches multiple non-geographic
                entities, or multiple canonical geographic nodes.
            AmbiguousGroupError: *container* is a name that several groups have,
                and no place with this name has any of their members.
            GroupCoverageError: *container* is a group whose list does not go
                back to *as_of*.
            UnknownOutputError: *to* is unknown or a list.
            ValueError: *entity_type* is empty, blank or a name that has changed.
            TypeError: *entity_type* is not a string or a collection of strings.
            ResolverClosedError: Resolver is closed.

        Examples:
            >>> r.within("Africa", entity_type="geo.country", to="iso3")   # ~54 ISO3
            >>> r.within("Europe", entity_type="geo.country")              # EntityRecords
            >>> r.within("Eastern Africa", entity_type="geo.country", to="iso3")
            >>> r.within(r.group("Africa", source="OECD"), to="name")
        """

        with Operation(self):
            target = None if to is None else self._scalar_target(to)
            kinds = None
            if entity_type is not None:
                kinds = check_entity_types(entity_type, argument="entity_type")

            as_of = coerce_as_of(as_of, of_groups=True)
            start = self._group_finder.containment_start(container, as_of)
            if kinds:
                self._context_checks.warn_unknown(kinds, "entity_type")
                if isinstance(self._runner, MultiPackRunner):
                    kinds = self._runner.with_shared_types(kinds)

            if not recursive:
                max_depth = 1 if max_depth is None else min(max_depth, 1)
            entity_ids = self._containment_api.contained_ids(
                start.nodes,
                members=start.members,
                entity_type=kinds,
                max_depth=max_depth,
                as_of=start.as_of,
                exclude_nested_countries=not any(
                    counts_country_links(node.entity_type) for node in start.nodes
                ),
            )
            values: list[EntityRecord] | list[_ScalarOutput]
            if target is not None:
                values = output_values(entity_ids, target, runner=self._runner)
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

    def _resolve_input(self, text: object, **options: Any) -> ResolutionResult:
        """Admit one lookup. ``ResolveFlow.resolve_input`` describes the options."""
        with Operation(self):
            return self._resolve_flow.resolve_input(text, **options)

    def _read_entity(self, pack_id: str | None, entity_id: str) -> EntityRecord | None:
        """Read the record of a result whose caller did not ask for the entity."""
        with Operation(self):
            return self._code_lookup.get_entity(pack_id, entity_id)

    def _namesake_labels(self, pack_id: str | None, entity_id: str) -> tuple[str, ...]:
        """Return what can tell an entity from another one of its name, best first."""
        from resolvekit._core.engine.enrichment import namesake_labels

        with Operation(self):
            find = self._find_in(pack_id)
            entity = find(entity_id)
            return () if entity is None else namesake_labels(entity, find)

    def _new_name(
        self, pack_id: str | None, entity: EntityRecord, name: str
    ) -> str | None:
        """Return the entity's name if the *name* in a review file is no longer one."""
        from resolvekit._core.engine.enrichment import new_name

        with Operation(self):
            return new_name(entity, name, self._find_in(pack_id))

    def _find_in(self, pack_id: str | None) -> "Callable[[str], EntityRecord | None]":
        """Return a lookup by ID in one domain, and then in the others.

        The country of an organization is in another domain.
        """
        from resolvekit._core.engine.enrichment import first_found

        def read(pack: str | None) -> "Callable[[str], EntityRecord | None]":
            return lambda one: self._code_lookup.get_entity(pack, one)

        return first_found(read(pack_id), read(None))

    def _without_capabilities(self, result: ResolutionResult) -> ResolutionResult:
        """Match the text of a result again, as if no capability of the user existed."""
        domain = result._resolve_domain
        with Operation(self):
            return self._resolve_flow.resolve_row(
                result.query_text or "",
                normalized_domain=None if domain is None else frozenset(domain),
                context=result._resolve_context,
                from_system=result._resolve_from_system,
                use_capabilities=False,
            )

    @overload
    def resolve(
        self,
        text: _LookupText | None,
        *,
        to: None = None,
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
        to: type[EntityRecord],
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
        text: _LookupText | None,
        *,
        to: _TextTarget | _BundledCodeSystem,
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
        text: _LookupText | None,
        *,
        to: Literal["aliases"],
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
        text: _LookupText | None,
        *,
        to: str,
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
        text: _LookupText | None,
        *,
        to: list[str],
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> str | None: ...
    @refuse_arguments(as_result="omit to= for the result")
    def resolve(
        self,
        text: object,
        *,
        to: _ResolveTarget = None,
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
                ``int`` and ``float`` are coerced to string (``840`` and
                ``840.0`` both become ``"840"``), matching the behaviour of
                :meth:`bulk` on numeric columns.  ``None`` is a text without
                a match, so it gives a NO_MATCH result, or ``None`` with
                ``to``.  ``bool`` and all other types raise ``TypeError``.
            to: Target representation.  ``None`` (default) returns a
                :class:`ResolutionResult`.
                A code-system name (``"iso3"``, ``"dcid"``) returns the matching
                code string.  An attribute name (``"continent"``, ``"name"``,
                ``"flag"``) returns that attribute.  A ``flag`` or ``numeric``
                column in the loaded data takes the place of the built-in one.
                ``EntityRecord`` returns the full entity record.  A list of names
                (``["iso3", "name"]``) is a fallback chain: the first name the
                entity has a value for wins, and the call returns that one string.
                A chain takes the same names as :meth:`to`.
                IDE-known canonical values: ``"iso3"``, ``"iso2"``, ``"numeric"``,
                ``"name"``, ``"flag"``, ``"continent"``, ``"aliases"``.
            domain: Optional domain(s), ``"geo"`` or ``["geo", "org"]``. Only these
                are searched. ``"org"`` includes bodies with member countries, such
                as the UN, whose records are in ``geo``.
            context: Optional resolution context (as_of date, entity_types, etc.).
            from_system: Match only this exact code system. When omitted,
                use the normal pack rules for the query, independent of output.
            include_entity: When True, populate ``result.entity`` with the full
                :class:`EntityRecord`.  Defaults to ``False`` for
                ``Resolver.resolve()`` to avoid per-call overhead.  It has no
                effect with ``to``.  Without it, ``iso2``, ``iso3``, ``name``
                and ``flag`` of the result read the entity when used, and raise
                ``ResolutionError`` once the resolver is closed.
            timeout: Maximum seconds to wait.  Falls back to the resolver's
                ``default_timeout`` when ``None``.
            min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes
                and names, and ``"fts"`` adds names with more or fewer words.
                Spelling corrections never qualify. Weaker candidates are dropped,
                and a call with none left returns
                NO_MATCH. ``None`` (default) accepts every match.
            prefer_types: Entity types that break a tie, such as
                ``"org.institution"``. An ambiguous result
                resolves when exactly one of the entities that carry the query
                as a code or name has one of these types or a subtype.
                Omit to use the resolver's ``PreferTypes`` capability. ``None``
                leaves ties unbroken.

        Returns:
            - ``to=None``: :class:`ResolutionResult`.
            - ``to="iso3"`` (or another code system): ``str | None``. For a
              code system other than ``iso2``, ``iso3`` or ``numeric`` that an
              entity lacks, an attribute of the same name is returned instead.
              The static type assumes no attribute shares a bundled code-system
              name, which holds for the bundled data.
            - ``to="aliases"``: ``list[str] | None``. Other attributes use
              their stored value types.
            - ``to=EntityRecord``: :class:`EntityRecord` or ``None``.
            - ``to=[...]``: ``str | None``.

            With ``to``, no match gives ``None``.

        Warns:
            ResolvekitWarning: When pivoting and the text was read by correcting its spelling.

        Raises:
            ValueError: If ``timeout <= 0``, if ``min_tier`` is not a known
                tier, or if ``domain`` is an empty list.
            TypeError: If *text* is a ``bool``, ``bytes``, ``list``, ``tuple``,
                or any other unsupported type.  ``int`` and ``float`` are
                accepted (coerced), and so is ``None``. Also if *to* is of an
                unsupported type.
            AmbiguousResolutionError: When pivoting and the result is ambiguous,
                and also without ``to`` when several entities have the code in
                ``from_system`` and ``prefer_types`` does not choose one.
            ResolutionError: When pivoting and the lookup failed.
            ResolutionTimeoutError: When pivoting and the time ran out.
            OutputMissingError: When the match has no value for ``to=``, or none
                for any name in a ``to=`` list.
            UnknownOutputError: When nothing loaded has a code system or attribute
                named in ``to=``, or a ``name:`` token is malformed. This is
                checked before the lookup.
            ResolverClosedError: If the resolver has been closed.
        """
        with Operation(self):
            target = None if to is None else self._output_target(to)
            result = self._resolve_input(
                text,
                domain=domain,
                context=context,
                from_system=from_system,
                include_entity=include_entity or to is not None,
                timeout=timeout,
                **self._match_rules(min_tier, prefer_types),
            )
            if from_system is not None and result._explicit_candidates:
                raise code_collision_error(result._explicit_candidates)
            if target is None:
                return result
            self._warn_if_corrected(text, result)
            return self._resolve_output(result, target)

    def _warn_corrected(self, text: object, entity_id: str) -> None:
        """Warn that *text* was read as an entity by correcting its spelling."""
        name = self._runner.canonical_names_by_id({entity_id}).get(entity_id, entity_id)
        warn_user(f"{text!r} was read as {name} by correcting the spelling.")

    def _warn_if_corrected(self, text: object, result: ResolutionResult) -> None:
        """Warn about a guess that the caller's value does not show."""
        if result.entity_id is None:
            return
        if is_corrected(result):
            self._warn_corrected(text, result.entity_id)
        elif result._is_partial:
            ids = {result.entity_id}
            name = self._runner.canonical_names_by_id(ids).get(*ids, *ids)
            warn_user(f"{text!r} was read as {name}, whose name has more words.")

    def _resolve_output(
        self,
        result: ResolutionResult,
        target: OutputSpec | OutputTarget | type[EntityRecord],
    ) -> _ResolveValue:
        """Return the output of a single lookup, or raise the lookup's error."""
        entity = resolved_entity(result)
        if entity is None:
            return None
        if isinstance(target, OutputSpec):
            return apply_output(entity, target)
        return cast(_ResolveValue, apply_target(entity, target))

    def resolve_id(
        self,
        text: str,
        *,
        on_ambiguous: IdOnAmbiguous = "raise",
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
                ``float`` are coerced to string (``840`` and ``840.0``
                both become ``"840"``), matching the behaviour of
                :meth:`bulk` on numeric columns.  ``None`` returns ``None``
                silently.  ``bool`` and all other types raise ``TypeError``.
            on_ambiguous: Behavior when multiple entities match.
                - ``"raise"`` (default): raises
                  :class:`AmbiguousResolutionError` with candidates.
                - ``"null"``: returns ``None`` on ambiguity.
                - ``"best"``: returns the top ranked candidate's entity_id, or
                  ``None`` if every candidate is an agency or a party of another
                  country than the context names, or if your capabilities disagree.
                  Raises on an explicit code collision or incomplete
                  exact-match evidence.
            from_system: Force-disambiguate input as a specific code system
                (e.g. ``"iso2"``).  When set, skips name resolution and goes
                directly to the code-lookup path.
            domain: Optional domain(s) to route to.
            context: Optional resolution context.
            timeout: Maximum seconds to wait.  Falls back to the resolver's
                ``default_timeout``.
            min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes
                and names, and ``"fts"`` adds names with more or fewer words.
                Spelling corrections never qualify. Weaker candidates are dropped,
                and a call with none left returns
                NO_MATCH. ``None`` (default) accepts every match.
            prefer_types: Entity types that break a tie, such as
                ``"org.institution"``. An ambiguous result
                resolves when exactly one of the entities that carry the query
                as a code or name has one of these types or a subtype.
                Omit to use the resolver's ``PreferTypes`` capability. ``None``
                leaves ties unbroken.

        Returns:
            Entity ID string, or None if no match.

        Warns:
            ResolvekitWarning: When the text was read by correcting its spelling.

        Raises:
            TypeError: If *text* is a ``bool``, ``bytes``, ``list``, or any
                other unsupported type.
            AmbiguousResolutionError: If ``on_ambiguous="raise"`` and the
                resolution is ambiguous, or if ``"best"`` meets an explicit
                code collision or incomplete exact-match evidence.
            ResolutionError: If the resolution pipeline errored.
            ResolutionTimeoutError: If the time ran out.
            ValueError: If ``on_ambiguous`` is not one of
                ``"raise"``, ``"null"``, or ``"best"``, ``min_tier`` is not
                a known tier, or ``domain`` is an empty list.
        """
        check_policy("on_ambiguous", on_ambiguous, IdOnAmbiguous)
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
            self._warn_if_corrected(text, result)
            return result.entity_id
        if result.is_ambiguous:
            candidate = select_ambiguous_candidate(result, on_ambiguous)
            if candidate is None:
                return None
            if candidate.is_spelling_correction:
                self._warn_corrected(text, candidate.entity_id)
            return candidate.entity_id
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

        Warns:
            ResolvekitWarning: When the text was read by correcting its spelling.

        Raises:
            AmbiguousResolutionError: If resolution is ambiguous
            ResolutionError: For any other non-resolved status
        """
        result = self.resolve(text, domain=domain, context=context)
        if result.is_resolved and result.entity_id is not None:
            self._warn_if_corrected(text, result)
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
        to: str | list[str] | None = None,
        fuzzy: SuggestFuzzy = "auto",
        context: ResolutionContext | dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> "list[SuggestionResult]":
        """Return a ranked typeahead suggestion list for *prefix*.

        Unlike :meth:`resolve`, ``suggest()`` always returns a ranked list.  Empty or whitespace-only prefixes
        return ``[]`` without touching the store. The entity whose code is the
        text, as ``resolve()`` reads it, comes first: ``"CHE"`` gives Switzerland.

        The result type is ``list[SuggestionResult]`` (importable from
        :mod:`resolvekit.types`).  ``SuggestionResult`` is a frozen
        Pydantic model with:

        - ``entity_id``, ``canonical_name``, ``entity_type``, ``pack_id``
        - ``match_class`` (:class:`~resolvekit.types.MatchClass`): how the
          candidate was found (``"exact_prefix"``, ``"token_prefix"``,
          ``"infix"``, ``"fuzzy"``).
        - ``fuzzy_score``: raw ``partial_ratio`` score (0-100) from RapidFuzz;
          ``None`` unless ``match_class == "fuzzy"``.
        - ``ranking_quality``: ``"ranked"`` when the entity type has prominence
          data, as most places do; ``"unranked"`` otherwise.
        - ``display``: ``to=``-rendered output string; ``None`` on miss.
        - ``highlight_ranges``: Unicode **code-point** offsets (NOT UTF-16),
          end-exclusive, into ``display``; JS/browser callers must convert.

        Args:
            prefix: Partial query string (``"unit"`` suggests United States).
            top_k: Maximum suggestions to return; clamped to [1, 100].
                Default 10.
            domain: Domain pack filter (e.g. ``"geo"``).  Same validation as
                :meth:`resolve`.
            entity_type: Entity types to return (e.g. ``"geo.country"``), with
                their subtypes.  Accepts a single string or list.  A type that no
                loaded module has matches nothing, with a ``ResolvekitWarning``.
            to: Output code system, attribute or name variant for ``display``
                (e.g. ``"iso3"``, ``"name"``), or a fallback list.  ``None`` (default) gives
                ``canonical_name``.
            fuzzy: Fuzzy-matching policy.
                ``"auto"`` (default): fuzzy on up to 25,000 names.
                In the ``geo`` domain it leaves out cities and ``geo.admin2`` to
                ``geo.admin5``.
                ``"always"``: force fuzzy regardless (caller accepts noise).
                ``"never"``: exact prefix and infix only.
                A fuzzy match is a misspelt name or the misspelt start of one, with
                one typo in four letters or more, two in eight (six for a whole
                name) and three in sixteen.
            context: Hints for capabilities of your own, as ``{"hints": {...}}``.
                It takes no filters.
            timeout: Per-call time budget in seconds.  Exceeding it returns
                partial results with a ``ResolvekitWarning`` rather than raising,
                and ``0`` returns ``[]``. A reranker that is running is not
                interrupted, and its answer counts.
                ``None`` falls back to the resolver's ``default_timeout``.

        Returns:
            ``list[SuggestionResult]``, sorted by match quality (best first),
            length at most ``top_k``.

        Raises:
            ResolverClosedError: If the resolver has been closed.
            UnknownDomainError: If *domain* names a domain that is not loaded.
            ValueError: If *fuzzy* is not one of its values, *domain* is an empty
                list or contains dotted names (use *entity_type* instead), nothing
                loaded has an output named in *to*, or *entity_type* is empty,
                blank or a name that has changed.
            TypeError: If *context* holds a filter, or *entity_type* is not a string
                or a collection of strings.
            UnknownContextKeyError: If no capability reads one of the hints.
        """
        hits, failures = self._suggest_with_evidence(
            prefix,
            top_k=top_k,
            domain=domain,
            entity_type=entity_type,
            to=to,
            fuzzy=fuzzy,
            timeout=timeout,
            context=context,
        )
        # A typeahead passes 0 once its own budget is spent.
        if ReasonCode.TIMEOUT in failures and timeout != 0:
            warn_user(
                "suggest() ran out of time, so suggestions can be missing or out of "
                "order. Give it a longer timeout."
            )
        return hits

    def _suggest_with_evidence(
        self,
        prefix: str,
        *,
        top_k: int,
        domain: str | list[str] | None,
        entity_type: str | list[str] | None,
        to: str | list[str] | None,
        fuzzy: SuggestFuzzy,
        timeout: float | None,
        context: ResolutionContext | dict[str, Any] | None = None,
    ) -> tuple[list["SuggestionResult"], tuple[ReasonCode, ...]]:
        """Keep validation and retrieval inside one admitted suggestion call."""
        with Operation(self):
            kinds = None
            if entity_type is not None:
                kinds = check_entity_types(entity_type, argument="entity_type")
            check_policy("fuzzy", fuzzy, SuggestFuzzy)
            domains = self._resolve_flow.check_options(domain, None)
            hints = hints_only(context, resolver=self, domains=domains)
            # A nested public suggestion owns its failures, even if its caller
            # is collecting evidence for a different query.
            token = retrieval_failures.set(NO_FAILURES)
            try:
                # A typeahead passes 0 once its own budget is spent.
                spent = timeout == 0 and not isinstance(timeout, bool)
                deadline = (
                    time.monotonic() if spent else self._resolve_flow.deadline(timeout)
                )
                spec = None if to is None else self._compile_output(to, "null")
                checks = self._context_checks
                if (
                    kinds
                    and isinstance(prefix, str)
                    and not checks.answers_without_data(prefix, deadline)
                ):
                    checks.warn_unknown(kinds, "entity_type")
                hits = self._suggest_flow.suggest(
                    prefix,
                    top_k=top_k,
                    domain=domain,
                    entity_types=kinds,
                    spec=spec,
                    fuzzy=fuzzy,
                    deadline=deadline,
                    context=hints,
                )
                failures = retrieval_failures.get() or NO_FAILURES
                return hits, failures.reasons
            finally:
                retrieval_failures.reset(token)

    @overload
    def bulk(
        self,
        values: "BulkColumn",
        *,
        to: None = None,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        on_no_match: OnNoMatch = "warn",
        on_ambiguous: OnAmbiguous = "warn",
        on_no_value: OnNoValue = "warn",
        on_error: OnError = "raise",
        fill_value: str | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
        timeout: float | None = None,
    ) -> "BulkResult[BulkColumn]": ...

    @overload
    def bulk(
        self,
        values: "BulkColumn",
        *,
        to: object,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        on_no_match: OnNoMatch = "warn",
        on_ambiguous: OnAmbiguous = "warn",
        on_no_value: OnNoValue = "warn",
        on_error: OnError = "raise",
        fill_value: str | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
        timeout: float | None = None,
    ) -> "BulkColumn": ...

    @refuse_arguments(**REMOVED_BULK_ARGUMENTS)
    def bulk(
        self,
        values: Any,
        *,
        to: Any = None,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        on_no_match: OnNoMatch = "warn",
        on_ambiguous: OnAmbiguous = "warn",
        on_no_value: OnNoValue = "warn",
        on_error: OnError = "raise",
        fill_value: str | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
        timeout: float | None = None,
    ) -> Any:
        """Resolve a collection of values in bulk using this resolver.

        Without ``to`` the call returns a :class:`BulkResult`, which holds the result
        of every row. With ``to`` it returns the values in the shape of the input, and
        issues one ``ResolvekitWarning`` that counts the rows without a value by
        cause, and names the texts that were read by correcting the spelling or as
        codes. Codes are not counted in a column that holds nothing else, unless they
        are numbers, or with ``from_system``.

        Each cause has a policy. ``"warn"`` gives ``None`` and counts the row in the
        warning. ``"null"`` gives ``None`` and leaves the row out of the warning.
        ``"raise"`` stops at the first such row.

        Capabilities of your own are asked about all distinct rows first, in groups
        of their ``batch_size``. That time counts towards ``timeout``, and not
        towards the ``default_timeout`` of a row. When one fails, the rows of that
        group are errors and follow ``on_error``.

        Args:
            values: Input collection: ``pd.Series``, ``pl.Series``,
                ``numpy.ndarray``, ``list``, ``tuple``, or ``dict``
                (resolves the values and returns a same-keyed dict).
            to: Output of each row: a code system, an attribute, or
                :class:`EntityRecord`. A list of names is a fallback chain: each row
                gets the first value its entity has, as text.
            domain: Optional domain filter.
            context: Optional resolution context. Each value applies to every row,
                and so does a list. A Series or a NumPy array has one value for each
                row. A parent name that several groups share raises
                ``AmbiguousGroupError``, whatever ``on_error`` is.
            from_system: Force code-system for lookup.
            on_no_match: Policy for a row without a match. ``"raise"`` raises
                ``ResolutionError``.
            on_ambiguous: Policy for a row that could mean several entities.
                ``"best"`` takes the first candidate that :meth:`resolve_id` can
                choose, and ``"raise"`` raises
                ``AmbiguousResolutionError``.
            on_no_value: Policy for a row that matched an entity without the output.
                ``"raise"`` raises ``OutputMissingError``. Needs ``to``.
            on_error: Policy for a row whose lookup failed. The default is
                ``"raise"``. ``"keep"`` gives the input value.
            fill_value: Text for every row whose value would be ``None``, whatever
                the cause. Empty inputs, and texts that ``Corrections`` ignores, stay ``None``. A
                filled row is still counted in the warning. Needs ``to``.
            min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes
                and names, and ``"fts"`` adds names with more or fewer words.
                Spelling corrections never qualify. Weaker candidates are dropped,
                and a row with none left is NO_MATCH. ``None`` (default) accepts every match.
            prefer_types: Entity types that break a tie, such as
                ``"org.institution"``. An ambiguous result
                resolves when exactly one of the entities that carry the query
                as a code or name has one of these types or a subtype.
                Omit to use the resolver's ``PreferTypes`` capability. ``None``
                leaves ties unbroken.
            timeout: Soft time budget in seconds, shared by all rows. Rows not
                reached in time are errors with the reason ``timeout`` and follow
                ``on_error``, so the default raises ``ResolutionTimeoutError``. Rows
                finished in time, and repeats of them, are kept.
                Capabilities of your own are asked about all rows first, so if the
                budget ends during those calls no row is matched. ``None`` gives each row the
                resolver's ``default_timeout``, if it has one.

        Returns:
            :class:`BulkResult` without ``to``. With ``to``, a column of values in the
            shape of the input. A Polars column of text has the type ``String``. A
            pandas column of names or codes has the text dtype of the installed
            pandas, with NaN or ``pandas.NA`` where other shapes have ``None``.

        Raises:
            ValueError: For an unknown policy, for ``fill_value`` or ``on_no_value``
                without ``to``, for an empty list in ``domain``, and for a list in
                ``context`` where the key takes one value.
        """
        with Operation(self):
            from resolvekit._core.api.bulk import _bulk_dispatch

            rules = self._match_rules(min_tier, prefer_types)
            return _bulk_dispatch(
                resolver=self,
                values=values,
                to=to,
                domain=domain,
                context=context,
                from_system=from_system,
                on_no_match=on_no_match,
                on_ambiguous=on_ambiguous,
                on_no_value=on_no_value,
                on_error=on_error,
                fill_value=fill_value,
                ask_capabilities=partial(
                    step.ask_ahead,
                    from_system=from_system,
                    policy=rules.get("policy"),
                )
                if (step := self._resolve_flow.capabilities) is not None
                and (from_system is None or step.overrides)
                else None,
                timeout=timeout,
                **rules,
            )

    def _output_of(
        self,
        result: "BulkResult",
        to: Any,
        *,
        on_no_value: str,
        fill_value: str | None,
    ) -> Any:
        """Return the output of every row of a finished result."""
        with Operation(self):
            from resolvekit._core.api.bulk import _output_of

            return _output_of(
                self, result, to, on_no_value=on_no_value, fill_value=fill_value
            )

    @refuse_arguments(confidence_threshold="use min_score=")
    def parse(
        self,
        text: str,
        *,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        to: str | list[str] | None = None,
        min_score: float | None = None,
        include_nil: bool = False,
        correct_spelling: bool = False,
        timeout: float | None = None,
    ) -> "ParseResult":
        """Extract and link every pack-known entity mention in ``text``.

        Returns a :class:`~resolvekit.ParseResult` of
        :class:`~resolvekit.ParsedEntity` (raw-input offsets,
        score, type, full ``.resolution.explain()``), ordered by ascending
        start offset.

        Two abstention channels: NIL spans (detected but not linked,
        status=NO_MATCH) appear only with ``include_nil=True``; gate-rejected
        spans (sentinel/short-input/word-boundary) always live on
        ``ParseResult.dropped_spans`` as a debug channel and are never emitted
        as entities.  By default the result holds only resolved entities, so
        ``e.score`` is a float on the common path.

        Cost is ``O(spans x packs x passes x pipeline)``; each span is a full
        pipeline run.  Repeated surfaces of the same entity-type within one
        call hit the query cache; distinct surfaces miss.  When ``to=`` is set,
        one ``get_entity`` hydration per RESOLVED span is added (SQLite point
        read; not currently batched).  Use one Resolver per worker thread.

        Capabilities of your own are asked about the mentions that pass the gates, and
        that time counts towards ``timeout``. A mention that one rejects is dropped. When
        one fails, its mentions are dropped and one warning gives their number.

        Args:
            text: Free-text input string.
            domain: Pack(s) to detect over.  ``None`` routes to all available.
            context: Resolution hints (country, as_of, etc.) broadcast to every
                span.
            to: Output pivot applied to each RESOLVED entity (e.g. ``"iso3"``).
                NIL spans get ``output=None``.  Does not collapse the result
                to a list; use ``.to_dataframe()["to"]`` for the column form.
            min_score: Minimum score to include a
                span.  ``None`` accepts every match.
            include_nil: When ``True``, spans that were detected and not linked are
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
            :class:`~resolvekit.ParseResult` with
            ``entities`` sorted by start offset and a ``dropped_spans``
            debug channel.

        Raises:
            ResolverClosedError: If the resolver has been closed.
            TypeError: If ``text`` is neither text nor a number.
            ValueError: If ``min_score`` is not a number in
                ``[0.0, 1.0]``, or ``domain`` is an empty list.
            UnknownDomainError: If ``domain`` names an unavailable pack.
        """
        parsed, _ = self._parse_with_evidence(
            text,
            domain=domain,
            context=context,
            to=to,
            min_score=min_score,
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
        min_score: float | None,
        include_nil: bool,
        correct_spelling: bool = False,
        timeout: float | None = None,
        bulk: bool = False,
        capability_call: "CapabilityCall | None" = None,
    ) -> tuple["ParseResult", ResolutionContext | None]:
        """Return the document and its prepared context under the same admission."""
        with Operation(self):
            # default_timeout is a per-lookup budget. One document or column
            # holds many lookups, so only an explicit timeout can cut it short.
            deadline = (
                self._resolve_flow.deadline(timeout) if timeout is not None else None
            )
            from resolvekit._core.api._pivot import apply_to_pivot
            from resolvekit._core.parse.engine import (
                ParseCall,
                ParseScope,
                parse_documents,
                target_packs,
            )
            from resolvekit._core.parse.result import ParseResult

            _validate_min_score(min_score)
            domains = self._resolve_flow.check_options(domain, None)
            spec = None if to is None else self._compile_output(to, "null")
            try:
                context = coerce_context(
                    context,
                    resolver=self,
                    domains=domains,
                    deadline=math.inf if deadline is None else deadline,
                )
            except TimeoutError:
                return ParseResult(
                    entities=[],
                    dropped_spans=[],
                    _pack_failures=(("parse", (ReasonCode.TIMEOUT,)),),
                ), None
            if bulk:
                from resolvekit._core.api.bulk.native import _capture_input

                batch = _capture_input(text)
                if batch.kind == "dict":
                    import warnings

                    warnings.warn(
                        "parse_bulk(dict) parses the keys and will no longer be supported. "
                        "Pass list(mapping) for keys or list(mapping.values()) for values.",
                        ResolvekitWarning,
                        stacklevel=3,
                    )
                values = batch.keys if batch.keys is not None else batch.items
            else:
                values = [text]
            # A missing value holds no mentions.
            rows = [coerce_lookup_input(value) or "" for value in values]
            for row in rows:
                if self._context_checks.warn(context, row, deadline=deadline):
                    break
            call = ParseCall(
                backend=self,
                capabilities=self._mention_capabilities(deadline, capability_call),
                include_nil=include_nil,
                correct_spelling=correct_spelling,
                deadline=deadline,
            )
            packs = target_packs(domain, self)
            searched, scoped_context = scoped(
                self._runner, domains, context or ResolutionContext()
            )
            packs += sorted((searched or frozenset()).difference(packs))
            scope = ParseScope(
                packs,
                context if scoped_context._scopes is None else scoped_context,
                min_score,
            )
            entities, dropped = parse_documents(
                rows, scope=scope, call=call, tag_rows=bulk
            )
            entities = apply_to_pivot(entities, spec, runner=self._runner)
            parsed = ParseResult(
                entities=entities,
                dropped_spans=dropped,
                _pack_failures=tuple(call.failures),
            )
            return parsed, context

    def _mention_capabilities(
        self, deadline: float | None, call: "CapabilityCall | None" = None
    ) -> "ResolverMentionCapabilities | None":
        """Return the custom capabilities for one ``parse()`` call, if there are any.

        *call* continues earlier questions, whose replies are used again.
        """
        step = self._resolve_flow.capabilities
        if step is None:
            return None
        from resolvekit._core.api.query.mentions import ResolverMentionCapabilities

        return ResolverMentionCapabilities(
            self, call or step.start(), deadline=deadline
        )

    @refuse_arguments(confidence_threshold="use min_score=")
    def parse_bulk(
        self,
        values: Any,
        *,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        to: str | list[str] | None = None,
        min_score: float | None = None,
        include_nil: bool = False,
        correct_spelling: bool = False,
        timeout: float | None = None,
    ) -> "ParseResult":
        """Parse a column of free-text values into a ragged ParseResult.

        Each row produces zero or more
        :class:`~resolvekit.ParsedEntity` objects; the
        result is an exploded flat list.  ``ParsedEntity.row_idx`` tags the
        source row (0-based) so consumers can re-join to the original column.
        ``.to_dataframe()`` yields the exploded table with columns
        ``[row_idx, surface, entity_id, entity_type, pack_id, status,
        score, start, end, to]``.  No cross-row deduplication.
        Use one Resolver per worker thread.

        Two abstention channels: ``include_nil=True`` surfaces
        detected spans that were not linked as NIL entities; gate-rejected
        spans always land on ``ParseResult.dropped_spans``.

        Cost is ``O(rows x spans x packs x passes x pipeline)``.  When
        ``to=`` is set, resolved IDs are hydrated once per pack.  ``None``/NaN rows contribute zero
        entities (no crash).

        Capabilities of your own are asked about the mentions of all rows together, and
        that time counts towards ``timeout``. A mention that one rejects is dropped. When
        one fails, its mentions are dropped and one warning gives their number.

        Args:
            values: Text column: ``list``, ``tuple``, ``pd.Series``,
                ``pl.Series``, or ``numpy.ndarray``.  Each element is the
                raw text for one row.
            domain: Pack(s) to detect over.  ``None`` routes to all available.
            context: Resolution hints broadcast to every span in every row.
            to: Output pivot applied to each RESOLVED entity.  ``None`` means
                no pivot; NIL spans always get ``output=None``.
            min_score: Minimum score.  ``None`` accepts every match.
            include_nil: Surface detected spans that were not linked when ``True``.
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
            :class:`~resolvekit.ParseResult` with all rows
            concatenated.  Each entity carries its ``row_idx``.

        Raises:
            ResolverClosedError: If the resolver has been closed.
            TypeError: If ``values`` is an unsupported type, or holds a value that
                is neither text nor a number.
            ValueError: If ``min_score`` is not a number in
                ``[0.0, 1.0]``, or ``domain`` is an empty list.
            UnknownDomainError: If ``domain`` names an unavailable pack.
        """
        parsed, _ = self._parse_with_evidence(
            values,
            domain=domain,
            context=context,
            to=to,
            min_score=min_score,
            include_nil=include_nil,
            correct_spelling=correct_spelling,
            timeout=timeout,
            bulk=True,
        )
        return parsed

    @overload
    def snap(
        self,
        *,
        query: str,
        candidates: list[str],
        max_distance: float = 0.5,
        to: _TextTarget | _BundledCodeSystem | list[str] | None = None,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> str | None: ...
    @overload
    def snap(
        self,
        *,
        query: str,
        candidates: list[str],
        max_distance: float = 0.5,
        to: type[EntityRecord],
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> EntityRecord | None: ...
    @overload
    def snap(
        self,
        *,
        query: str,
        candidates: list[str],
        max_distance: float = 0.5,
        to: str,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> _StringTargetResult: ...
    def snap(
        self,
        *,
        query: str,
        candidates: list[str],
        max_distance: float = 0.5,
        to: _ResolveTarget = None,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> _OutputValue:
        """Return the closest match among *candidates*.

        Args:
            query: The query string to match.
            candidates: Entity IDs or free-text labels to match against. One that
                equals the query, letter case and spaces aside, is the answer, even if
                it names no entity. "3.0" equals "3".
            max_distance: How loose the match may be, from 0 to 1. A match needs a
                score of at least ``1 - max_distance``. Up to the default, the
                match must also be the answer of :meth:`resolve`, or the only
                candidate among the entities that it cannot tell apart. A part of a
                name counts if a search finds it in no other loaded name. A larger value gives
                the closest candidate although :meth:`resolve` would not.
            to: Output of the match, a string, a fallback list or ``EntityRecord``.
                ``None`` (default) returns the candidate. For the entity ID, pass
                ``EntityRecord`` and read ``entity_id``.
                An output that the match lacks raises, as in :meth:`resolve`.
            domain: Optional domain filter. A candidate that names only entities outside
                *domain* and *context* is never the answer.
            context: Resolution hints, as a ``ResolutionContext`` or a plain ``dict``.
                Dict shorthand keys: ``country`` (ISO alpha-2/alpha-3 or a country
                name like ``"France"``), ``entity_types``, ``parent_ids``,
                ``attributes`` (values that stored attributes must have) and
                ``as_of``. An empty dict is treated as no context. Keys that
                do not exist or that no searched domain can apply raise
                ``UnknownContextKeyError``.
            timeout: Time budget in seconds for the whole call, including the
                candidate labels and the context. ``ResolutionError`` is raised when
                it runs out. ``None`` gives each label and the country name in the
                context the resolver's ``default_timeout``, if it has one, and does
                not limit the search.

        Returns:
            The closest matching candidate as written in *candidates*, or its
            output for ``to``.  ``None`` when no candidate is accepted. If several
            candidates name the matched entity, the first of them is returned.
            When the query is a name or code of several candidates, the answer is
            the one :meth:`resolve` would choose if only the candidates existed, or
            ``None`` if it would find the query ambiguous. For a misspelt query, the
            corrected name counts as the query. It is ``None`` too when only
            an ambiguous candidate can mean what the query names, and with *to* when
            the candidate that equals the query does not name one entity.

        Warns:
            ResolvekitWarning: When the query was read by correcting its spelling.

        Raises:
            ResolutionTimeoutError: If ``timeout`` runs out.
            ResolutionError: If the lookup of a candidate label fails, or if no
                candidate is accepted and part of the search failed.
            TypeError: If *to* is of an unsupported type, or *query* or a candidate
                is neither text nor a number.
            UnknownOutputError: If nothing loaded has an output named in *to*, or a name
                in its language.
            ValueError: If *domain* is an empty list.
        """
        with Operation(self):
            target = None if to is None else self._output_target(to)
            chain = target if isinstance(target, OutputSpec) else None
            return self._snap_with_spec(
                query=query,
                candidates=candidates,
                max_distance=max_distance,
                spec=chain,
                to=target if chain is None else None,
                domain=domain,
                context=context,
                timeout=timeout,
            )

    def _resolve_with_spec(
        self,
        text: object,
        *,
        spec: OutputSpec,
        domain: str | list[str] | None = None,
        context: ResolutionContext | dict[str, Any] | None = None,
        from_system: str | None = None,
        timeout: float | None = None,
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
    ) -> str | None:
        """Resolve *text* for a view and return the output that *spec* describes."""
        result = self._resolve_input(
            text,
            domain=domain,
            context=context,
            from_system=from_system,
            include_entity=True,
            timeout=timeout,
            **self._match_rules(min_tier, prefer_types),
        )
        if from_system is not None and result._explicit_candidates:
            raise code_collision_error(result._explicit_candidates)
        self._warn_if_corrected(text, result)
        return cast("str | None", self._resolve_output(result, spec))

    def _snap_with_spec(
        self,
        *,
        query: str,
        candidates: list[str],
        spec: "OutputSpec | None" = None,
        max_distance: float = 0.5,
        to: Any = None,
        domain: str | list[str] | None = None,
        context: "ResolutionContext | dict[str, Any] | None" = None,
        timeout: float | None = None,
    ) -> Any:
        """Find the closest candidate for ``snap()``, or for a view with its *spec*."""
        from resolvekit._core.api.search.snap import _snap_dispatch

        deadline = self._resolve_flow.deadline(timeout) if timeout is not None else None
        try:
            context = coerce_context(
                context,
                resolver=self,
                domains=self._resolve_flow.check_options(domain, None),
                deadline=deadline,
            )
            candidates = list(candidates)
            text = coerce_lookup_input(query)
            if candidates and text is not None:
                self._context_checks.warn(
                    context,
                    text,
                    deadline=self._resolve_flow.deadline(None)
                    if deadline is None
                    else deadline,
                )

            return _snap_dispatch(
                resolver=self,
                query=text,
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

    @refuse_arguments(on_missing="use on_no_value")
    def to(
        self,
        output: "str | list[str]",
        *,
        on_no_value: ViewOnNoValue = "auto",
    ) -> "OutputView":
        """Return an :class:`~resolvekit.types.OutputView` bound to *output*.

        The view forwards ``resolve``/``bulk``/``snap`` applying the compiled
        output spec; ``resolve_id`` always returns entity_id (unaffected).

        Args:
            output: Code system, attribute or name variant, or a fallback chain
                list (e.g. ``"iso3"`` or ``["iso3", "name"]``). The view returns
                every value as text.
            on_no_value: What to do with a match that lacks the output. ``"auto"``
                (default) raises ``OutputMissingError`` for one value, and is
                ``"warn"`` in ``bulk()``. ``"raise"`` always raises, and ``"null"``
                always gives ``None``.

        Returns:
            An :class:`~resolvekit.types.OutputView` instance.
        """
        # Deferred import to avoid the import cycle: output_view imports Resolver
        # (TYPE_CHECKING only), and this method is the only call site.
        from resolvekit._core.api.output_view import OutputView

        return OutputView(
            _resolver=self,
            _spec=self._compile_output(output, on_no_value),
        )

    def _resolve_explained(
        self,
        text: str,
        *,
        domain: str | list[str] | None = None,
        context: ResolutionContext | None = None,
        verbosity: "Verbosity | str" = Verbosity.STANDARD,
        timeout: float | None = None,
        capability_answers: "RowAnswers | None" = None,
    ) -> ExplainedResolution:
        """Resolve with tracing, for ``result.explain()``.

        Implements the ``Explainer`` protocol.
        """
        sink = MemoryTraceSink()
        query: Query | None = None
        details: PipelineResult | None = None

        def collect(prepared: Query, pipeline: PipelineResult) -> None:
            nonlocal query, details
            query, details = prepared, pipeline

        started = time.perf_counter()
        result = self._resolve_input(
            text,
            domain=domain,
            context=context,
            from_system=None,
            include_entity=False,
            timeout=timeout,
            on_detailed=collect,
            trace_sink=sink,
            capability_answers=capability_answers,
        )
        total_ms = (time.perf_counter() - started) * 1000
        builder = ScorecardBuilder(verbosity=Verbosity(verbosity))
        if details is None:  # The text has no normalized form.
            card = builder.build(
                query=None,
                result=result,
                pack_id=result.pack_id,
                source=result._explanation_source,
            )
        else:
            card = builder.build(
                query=query,
                result=result,
                candidates=details.candidates,
                pack_id=details.pack_id,
                trace_events=sink.get_events(),
                source=result._explanation_source,
                pack_normalizations=details._pack_normalizations,
                total_ms=total_ms,
            )
        return ExplainedResolution(result, card)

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

    @classmethod
    @refuse_arguments(
        **REMOVED_OPTIONS | {"domains": "a table has one domain; set it with domain="}
    )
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
        valid_from: str | None = None,
        valid_until: str | None = None,
        cache: bool = True,
        warm: bool = True,
        capabilities: Sequence[Capability] | _Unset = UNSET,
        **resolver_kwargs: Any,
    ) -> "Resolver":
        """Stand up a standalone resolver from user-supplied records.

        Every row mints a new entity under ``<namespace>/<id>``; there is no
        base to link against.  Pass ``attrs="rest"`` to keep all unlisted
        columns as entity attributes; the default drops them.

        Two rows cannot have the same ``id``. Put several aliases of one entity
        in one row, as a list. The build is sized for up to ~1e5 rows. Larger
        inputs are accepted but are slower.

        Args:
            data: Records in any supported form: ``list[dict]``, ``dict``
                (ID to record), CSV/JSON/JSONL file path, or a pandas/polars
                DataFrame (duck-typed; neither library is imported).
            domain: Domain name, such as ``"currency"``. Results show it as
                ``pack_id``, and ``domain=`` and ``ForDomain`` accept it.
                ``"geo"`` and ``"org"`` use the matching rules of those
                domains, and any other name the generic rules. ``"org"``
                corrects misspelt names in data of any size, and the generic
                rules in data with up to 25,000 names. Must match
                ``^[a-zA-Z0-9][a-zA-Z0-9_-]*$``.
            namespace: Entity-ID prefix (e.g. ``"my_widgets"``).  Defaults to
                *domain*.  Must match ``^[a-zA-Z0-9][a-zA-Z0-9_-]*$``.
            name: Required. Canonical name column name(s).
            id: Column whose values become entity-ID seeds.  With
                ``None``, the keys of a ``dict`` are the seeds, and other
                records are numbered in order.
            aliases: Alias column name(s).
            codes: Code columns.  In list form, ``["sku"]``, the system name is
                the column name.  Dict form, ``{"sku": "product_code"}``, maps
                system to column.
            attrs: Attribute columns, ``"rest"`` (keep all unlisted), or
                ``None`` (default, drops unlisted columns).
            entity_type: Column name or literal to stamp on all entities.
                Defaults to *domain*, also for a row with a blank cell in the
                column.
            valid_from: Column of the first day on which a record is valid. A lookup
                with ``as_of`` in its context leaves out the records that are not
                valid on that day. Cells take what ``as_of`` takes, and a blank one
                is no limit.
            valid_until: Column of the first day on which a record is no longer valid.
            cache: Cache the built pack on disk under the configured cache
                directory.  ``True`` (default) reuses an identical-input build on
                subsequent calls; ``False`` always rebuilds to a fresh temp dir.
            warm: Start a background index warm-up on construction (see
                ``Resolver.__init__`` for full docs).
            **resolver_kwargs: Forwarded verbatim to
                :meth:`from_datapacks` (e.g. ``default_timeout``).

        Note:
            ``from_records`` does not accept a ``columns=`` shorthand (unlike
            :meth:`augment`).  To map a non-standard column name, pass the
            actual column name directly, e.g. ``name="country_name"`` or
            ``codes={"iso3": "iso3_col"}``.

        Returns:
            A new :class:`Resolver` resolving against the built pack.

        Raises:
            RecordsError: If records have no name, a repeated ID, a value
                that cannot be stored, or a *valid_until* that is not after
                *valid_from*. It lists all of them. Also if a row is not
                a dict, or a CSV row has more filled cells than the header.
            ValueError: If *domain* or *namespace* contains disallowed
                characters (path-traversal guard), or *entity_type* is blank.
            ValueError: If *name* is missing, or a column named in *name*, *id*,
                *aliases*, *codes*, *attrs*, *valid_from* or *valid_until* does not
                exist in the records.
            ValueError: If a listed code system or attribute has a name for which
                ``to=`` returns a built-in output, such as ``"name"``, or an
                attribute has the name of a code read from another column.
        """
        from resolvekit._core.api._spec_inputs import RecordTable, open_sources

        try:
            signature(cls.from_datapacks).bind_partial(**resolver_kwargs)
        except TypeError as error:
            raise TypeError(f"from_records() {error}") from None
        table = RecordTable(
            data,
            {
                "domain": domain,
                "namespace": namespace,
                "name": name,
                "id": id,
                "aliases": aliases,
                "codes": codes,
                "attrs": attrs,
                "entity_type": entity_type,
                "valid_from": valid_from,
                "valid_until": valid_until,
                "cache": cache,
            },
        )
        resolver, _ = open_sources(
            cls,
            [table],
            {**_matching_options(capabilities), **resolver_kwargs},
            warm=warm,
        )
        return resolver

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
        valid_from: str | None = None,
        valid_until: str | None = None,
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
        valid_from: str | None = None,
        valid_until: str | None = None,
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
        valid_from: str | None = None,
        valid_until: str | None = None,
        on_miss: "Literal['mint', 'skip', 'error']" = "skip",
        namespace: str | None = None,
        return_report: bool = False,
        cache: bool = True,
    ) -> "Resolver | AugmentResult":
        """Attach extra codes, aliases, or attributes to this resolver's base entities.

        Links each row against the visible catalogue, then creates a resolver
        with a verified overlay and fresh query caches.

        ``"name"`` in *link_on* matches exact stored names and aliases. The
        input label comes from ``columns["name"]`` or the ``name`` field. A row
        with neither is named from the *add_aliases* columns or, when none are
        given, from the first code system in *link_on*, else the first
        *add_codes* column.

        *namespace* is used only when ``on_miss="mint"``; it prefixes newly
        minted entity IDs.  When unset, the base domain is used.

        Args:
            data: Records to attach, in any form that :meth:`from_records` takes.
            link_on: Ordered list of systems to try for linking.  Each entry
                must be ``"name"`` or a system present in
                ``self.code_systems()``.  Empty list is rejected (use
                :meth:`from_records` to stand up a standalone pack). If no entity
                has a code of the row, a later entry does not link the row to an
                entity with another code in that system. A code that an entity had
                before an earlier call replaced it links only with a later entry.
            columns: Column name to read for each role or code system.
            add_codes: Code columns to write. A dict maps systems to output
                columns independently from the lookup columns in ``columns``.
            add_aliases: Alias column name(s) to add.
            add_attrs: Attribute columns to add, or ``"rest"`` for all
                unlisted columns.
            valid_from: Column of the first day on which a new entity is valid, as in
                :meth:`from_records`. A row that links to a loaded entity does not
                change its dates.
            valid_until: Column of the first day on which a new entity is no longer
                valid.
            on_miss: Behaviour for rows that do not link.
                ``"skip"`` (default, drops the row),
                ``"mint"`` (creates a new entity after an evaluated miss with
                a usable label),
                ``"error"`` (raises ``ValueError``).
            namespace: Entity-ID prefix for minted rows.  Required when
                ``on_miss="mint"`` and the default domain prefix is not
                desired.  Must match ``^[a-zA-Z0-9][a-zA-Z0-9_-]*$``.
            return_report: When ``True``, return an :class:`AugmentResult`
                carrying the new resolver, tally counters and a message for
                each skipped and ambiguous row, for each code of a row that
                another entity has or had, and for each row that links by a code
                to an entity with another ID and another name.  The default returns
                only the resolver.  When the overlay is served from
                the cache (``cache=True`` and identical inputs), tally counters
                are read from a ``byod_tally.json`` sidecar persisted at build
                time, so they equal those from the first build.
            cache: Reuse an identical overlay build when using the built-in
                resolver and backend. ``False`` always builds privately.

        Returns:
            A new :class:`Resolver` (or :class:`AugmentResult` when
            ``return_report=True``) composing the original base + overlay.

        Warns:
            ResolvekitWarning: If no row was linked or added, or if the table has no column for an
                entry in *link_on*. Also if it leaves out a row that *on_miss* does not
                ask to leave out, such as an ambiguous one, if rows with dates link
                to a loaded entity, if a row gives its entity a code that another one
                has, if it creates an entity with a code that another one had, or
                if a row links by a code to an entity with another ID and another
                name. IDs are read from ``columns={"id": ...}``.

        Raises:
            RecordsError: If records have a value that cannot be stored, do not
                link when ``on_miss="error"``, would create an entity with the
                ID of a loaded one, or give one new entity names, codes,
                attributes or dates that would be lost, or a loaded one codes or
                attributes that would be lost. It lists all of them. Also if a
                row is not a dict, or a CSV row has more filled cells than the
                header.
            ValueError: If *link_on* is empty.
            ValueError: If any *link_on* entry is not ``"name"`` and not in
                ``self.code_systems()``.
            ValueError: If the table lacks a column named in *add_codes*,
                *add_aliases*, *add_attrs*, *valid_from* or *valid_until*, or one
                that *columns* maps to. *columns* does not apply to *add_attrs* and
                the two dates.
            ValueError: If an added code system or attribute has a name for which
                ``to=`` returns a built-in output, such as ``"name"``, or an
                attribute has the name of a code read from another column.
            ValueError: If *namespace* contains disallowed characters.
            ValueError: If this resolver has more than one domain and the
                target domain is ambiguous.
            ResolverClosedError: If the resolver has been closed.
        """
        from resolvekit._core.byod.prepare import (
            cleanup_failed_open,
            prepare_augment_pack,
        )
        from resolvekit._core.byod.result import overlay_report

        # Keep the runtime through intake and pin files independently.
        # A custom loader may close a reader before it finishes reopening.
        with Operation(self), self._reserve_files():
            # Pack bytes identify link semantics only for the built-in lookup path.
            cache = (
                cache
                and type(self) is Resolver
                and self._opened.compiled is not None
                and type(self._runner) is MultiPackRunner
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
                valid_from=valid_from,
                valid_until=valid_until,
                on_miss=on_miss,
                namespace=namespace,
                cache=cache,
                loaded_modules=self._loaded_modules,
                loaded_overlays=self._loaded_overlays,
                store_for_domain=self._runner.store_for_domain,
            )

            with cleanup_failed_open(prep.outcome):
                new_resolver = self._open_augmented(prep)

        if return_report:
            return overlay_report(new_resolver, prep.outcome)
        return new_resolver

    def _open_augmented(self, prep: "AugmentPrep") -> "Resolver":
        """Reopen the original catalogue with one extra layer and fresh caches."""
        selection = CatalogueSelection(
            prep.base_packs, (*prep.prior_overlays, prep.output)
        )
        outcome = prep.outcome
        private = SharedDirectory(outcome.pack_dir) if outcome.private else None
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
        from resolvekit._core.catalogue.opening import open_catalogue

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
            ids_follow_rows=self._ids_follow_rows,
        )


# Preserve public dispatch when integrations wrap or replace the scalar method.
_STANDARD_RESOLVE = Resolver.resolve
