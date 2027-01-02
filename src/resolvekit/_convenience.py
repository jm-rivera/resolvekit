"""Module-level convenience functions for resolvekit.

Lookups use the active override or the shared process default. For example,

    import resolvekit
    resolvekit.resolve_id("United States")  # -> "country/USA"
"""

from __future__ import annotations

import atexit
import logging
import os
import threading
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, overload
from weakref import WeakSet

from resolvekit._core.arguments import (
    REMOVED_BULK_ARGUMENTS,
    refuse_arguments,
    refuse_code_arguments,
)
from resolvekit._core.config import UNSET
from resolvekit._core.config import configure as _configure_core
from resolvekit._lazy import load_core

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import date

    from resolvekit._core.api.groups import Group, GroupList
    from resolvekit._core.api.modules import ModuleInfo
    from resolvekit._core.api.output_view import OutputView
    from resolvekit._core.api.policies import (
        OnAmbiguous,
        OnError,
        OnNoMatch,
        OnNoValue,
        ViewOnNoValue,
    )
    from resolvekit._core.api.query.match_policy import MinTier, TypePreference
    from resolvekit._core.api.resolver import (
        Resolver,
        _OutputValue,
        _ResolveTarget,
        _ResolveValue,
        _TextTarget,
    )
    from resolvekit._core.model import EntityRecord, ResolutionContext
    from resolvekit._core.model.bulk_result import BulkColumn, BulkResult
    from resolvekit._core.model.entity_attributes import _BundledCodeSystem
    from resolvekit._core.model.result import SuggestionResult
    from resolvekit._core.parse.result import ParseResult
    from resolvekit._core.util.lookup_input import _LookupText

logger = logging.getLogger(__name__)

_lock = threading.Lock()
# Opening the default can take seconds under the first lock. Calls need only this one.
_calls_lock = threading.Lock()
_default: Resolver | None = None
# The calls in progress on each process default, and the ones that reset() discarded.
_calls: Counter[Resolver] = Counter()
_discarded: WeakSet[Resolver] = WeakSet()
_override: ContextVar[tuple[int, Resolver] | None] = ContextVar(
    "resolvekit_override", default=None
)


def _reset_default_after_fork() -> None:
    """Module-level fork hook: discard the parent's default after fork.

    Replace the singleton lock in case a vanished thread held it at fork.
    Subsequent singleton access in the child constructs a fresh resolver.

    Do NOT call ``_default.close()`` here: a thread that no longer exists may
    hold one of the resolver's locks. Dropping the reference can free the
    resolver at once. Its connection pools then leave the connections of the
    parent open, and the parent closes them.
    """
    global _default, _lock, _calls_lock
    _lock = threading.Lock()
    _calls_lock = threading.Lock()
    _calls.clear()
    _default = None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_default_after_fork)


def _get_override() -> Resolver | None:
    """Return the scoped resolver, if there is one."""
    scoped = _override.get()
    if scoped is None:
        return None
    pid, resolver = scoped
    # A token reset or a copied context can restore a pre-fork binding.
    if pid != os.getpid():
        raise RuntimeError(
            "The active resolver override was inherited across a fork. "
            "Use override() with a resolver constructed in the child."
        )
    return resolver


def _get_default() -> Resolver:
    """Return the scoped resolver or lazily create the process default.

    After a fork, ``os.register_at_fork(after_in_child=...)`` clears the
    inherited resolver so the child constructs its own.
    """
    global _default
    if (scoped := _get_override()) is not None:
        return scoped
    if _default is not None:
        return _default
    with _lock:
        if _default is not None:
            return _default
        from resolvekit._core.api.resolver import Resolver

        _default = Resolver.auto()
        logger.debug("Resolver initialized for pid %d", os.getpid())
        return _default


class _ActiveResolver:
    """The resolver for one call. :func:`reset` does not close a default under it.

    A resolver that the caller names or passed to :func:`override` is the caller's to
    close, so only calls on the process default are counted.

    Args:
        chosen: The resolver that the caller names. None means the active one.
    """

    __slots__ = ("_chosen", "_counted")

    def __init__(self, chosen: Resolver | None = None) -> None:
        self._chosen = chosen
        self._counted: Resolver | None = None

    def __enter__(self) -> Resolver:
        owned = _get_override() if self._chosen is None else self._chosen
        if owned is not None:
            return owned
        while True:
            resolver = _get_default()
            with _calls_lock:
                # Another thread can call reset() before this one is counted.
                if resolver not in _discarded:
                    _calls[resolver] += 1
                    self._counted = resolver
                    return resolver

    def __exit__(self, *_: object) -> None:
        resolver = self._counted
        if resolver is None:
            return
        with _calls_lock:
            if resolver not in _calls:
                return  # The process forked during the call.
            _calls[resolver] -= 1
            if _calls[resolver]:
                return
            del _calls[resolver]
            is_discarded = resolver in _discarded
        if is_discarded:
            resolver.close()


@contextmanager
def override(resolver: Resolver) -> Iterator[Resolver]:
    """Temporarily use a caller-owned resolver for module-level lookups.

    Yields the resolver and restores the previous binding on exit. The
    binding follows Python's context variable rules. A forked child must
    supply its own resolver to use lookups inside an inherited scope.

    Raises:
        TypeError: If ``resolver`` is not a :class:`Resolver`.
        ResolverClosedError: If ``resolver`` is closed.
    """
    from resolvekit._core.api.resolver import Resolver

    if not isinstance(resolver, Resolver):
        raise TypeError("resolver must be a Resolver")
    if resolver._closed:
        from resolvekit._core.errors_base import ResolverClosedError

        raise ResolverClosedError("Cannot override with a closed Resolver")
    token = _override.set((os.getpid(), resolver))
    try:
        yield resolver
    finally:
        _override.reset(token)


def default() -> Resolver:
    """Return the active override or the singleton default resolver.

    The process default is created on first use with :meth:`Resolver.auto`
    and reused until :func:`reset` or :func:`configure` is called. It holds the
    modules whose data ships with an installed package. Downloaded data loads by
    name, as in ``Resolver.from_modules(module_ids=["geo.countries",
    "geo.cities"])``.
    """
    return _get_default()


@refuse_arguments(
    default_to='use rk.to("iso3"), which returns a view with that output',
    on_missing="pass on_no_value to rk.to()",
)
def configure(
    *,
    auto_download: bool | None | object = UNSET,
    cache_dir: str | Path | None | object = UNSET,
) -> None:
    """Configure resolvekit runtime behavior and discard the default resolver.

    The next lookup that uses the process default opens a new resolver with the
    updated configuration. The old one is not closed: a resolver, view or group
    obtained from it keeps working, and its connections are released when nothing
    uses it. A result needs its resolver to be alive for ``explain()``, and for
    shortcuts such as ``iso3`` when its ``entity`` is not populated. :func:`reset`
    closes the resolver. Scoped bindings established by :func:`override` stay
    active.

    Omitting a parameter leaves any previously configured value unchanged.
    The output of a lookup is not a process setting: use :func:`to`.

    Args:
        auto_download: If True, opening a resolver that names a remote module
            downloads its data when it is missing. The default resolver names
            none, so it never downloads. ``None`` resets to the environment
            variable ``RESOLVEKIT_AUTO_DOWNLOAD``, and to disabled when it is unset.
            Omitting leaves the current setting unchanged.
        cache_dir: Custom cache directory for remote data packs.
            ``None`` removes a custom path, so ``RESOLVEKIT_CACHE_DIR`` or the
            default applies.
            Omitting leaves the current setting unchanged.

    Raises:
        TypeError: When ``default_to`` or ``on_missing`` is passed.
    """
    _configure_core(
        auto_download=auto_download,  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        cache_dir=cache_dir,  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    )
    global _default
    with _lock:
        _default = None


def reset() -> None:
    """Close and discard the process default. Scoped bindings stay in place.

    Module-level calls that other threads have in progress finish, and the last one
    closes the resolver. A resolver, view or Polars expression obtained before does not
    work afterwards.
    """
    global _default
    with _lock:
        resolver, _default = _default, None
    if resolver is None:
        return
    with _calls_lock:
        _discarded.add(resolver)
        if resolver in _calls:
            return
    resolver.close()


atexit.register(reset)


@refuse_arguments(on_missing="use on_no_value")
def to(
    output: str | list[str],
    *,
    on_no_value: ViewOnNoValue = "auto",
) -> OutputView:
    """Return an :class:`~resolvekit.types.OutputView` from the active resolver.

    Convenience wrapper around :meth:`Resolver.to` on the active
    resolver.  The view binds *output* as a fixed output spec so every call
    through it returns the configured representation.

    Args:
        output: Target code system, attribute or name variant (e.g. ``"iso3"``,
            ``["iso3", "name"]``, ``"name:fr"``).
        on_no_value: What to do with a match that lacks the output. ``"auto"``
            (default) raises ``OutputMissingError`` for one value, and is ``"warn"``
            in ``bulk()``. ``"raise"`` always raises, and ``"null"`` always gives
            ``None``.

    Returns:
        An :class:`~resolvekit.types.OutputView` bound to
        *output*.
    """
    return _get_default().to(output, on_no_value=on_no_value)


@refuse_arguments(as_result="omit to= for the result")
def resolve(
    text: _LookupText | None,
    *,
    to: _ResolveTarget = None,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict[str, Any] | None = None,
    from_system: str | None = None,
    include_entity: bool = True,
    timeout: float | None = None,
    min_tier: MinTier | None = None,
    prefer_types: TypePreference = UNSET,
) -> _ResolveValue:
    """Resolve a single text string using the active resolver.

    Module-level ``resolve()`` defaults to ``include_entity=True``, so the
    record is there without a second call.  Use ``Resolver.resolve()``
    (``include_entity=False`` by default) for pipeline use.

    Args:
        text: The text or code to resolve.  ``str`` is used as-is.
            ``int`` and ``float`` are coerced to string (``840`` and
            ``840.0`` both become ``"840"``), matching the behaviour of :func:`bulk`
            on numeric columns.  ``None`` is a text without a match.
            ``bool`` and all other types raise ``TypeError``.
        to: Target representation pivot (e.g. ``"iso3"``, ``"name"``).
            Omit it, or pass ``None``, for a :class:`ResolutionResult`.
            A list of names is a fallback chain that returns the first value the
            entity has. An entity with no value raises
            :class:`~resolvekit.errors.OutputMissingError`.
        domain: Optional domain(s), ``"geo"`` or ``["geo", "org"]``. Only these
            are searched. ``"org"`` includes bodies with member countries, such
            as the UN, whose records are in ``geo``.
        context: Optional resolution context.
        from_system: Force-disambiguate input as a specific code system.
        include_entity: Populate ``result.entity``. Defaults to ``True``
            at the module level.
        timeout: Maximum seconds to wait.
        min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes and
            names, and ``"fts"`` adds names with more or fewer words. Spelling
            corrections never qualify. With no candidate left, the result is
            NO_MATCH.
        prefer_types: Entity types that break a tie, such as
            ``"org.institution"``. An ambiguous result resolves
            when exactly one of the entities that carry the query as a code or
            name has one of these types or a subtype.
            Omit to use the resolver's ``PreferTypes`` capability. ``None``
            leaves ties unbroken.

    Returns:
        A :class:`~resolvekit.ResolutionResult` without ``to``. With ``to``, the
        requested code, attribute or entity record, or ``None`` when nothing
        matches.

    Warns:
        ResolvekitWarning: When ``to`` is given and the text was read by correcting its spelling.
    """
    with _ActiveResolver() as resolver:
        return resolver.resolve(
            text,
            to=to,
            domain=domain,
            context=context,
            from_system=from_system,
            include_entity=include_entity,
            timeout=timeout,
            min_tier=min_tier,
            prefer_types=prefer_types,
        )


def resolve_id(
    text: str,
    *,
    on_ambiguous: Literal["raise", "null", "best"] = "raise",
    from_system: str | None = None,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict[str, Any] | None = None,
    timeout: float | None = None,
    min_tier: MinTier | None = None,
    prefer_types: TypePreference = UNSET,
) -> str | None:
    """Resolve text and return entity_id or None.

    Args:
        text: Text to resolve.  ``str`` is used as-is.  ``int`` and
            ``float`` are coerced to string (``840`` and ``840.0``
            both become ``"840"``), matching the behaviour of :func:`bulk`
            on numeric columns.  ``None`` returns ``None`` silently.
            ``bool`` and all other types raise ``TypeError``.
        on_ambiguous: Behavior when multiple entities match.
            - ``"raise"`` (default): raises :class:`AmbiguousResolutionError`.
            - ``"null"``: returns ``None`` on ambiguity.
            - ``"best"``: returns the top candidate's entity_id, or ``None`` if
              every candidate is an agency or a party of another country than the
              context names, or if your capabilities disagree. Raises on an
              explicit code collision or incomplete exact-match evidence.
        from_system: Force-disambiguate input as a specific code system
            (e.g. ``"iso2"``).
        domain: Optional domain(s) to route to.
        context: Optional resolution context.
        timeout: Maximum seconds to wait.
        min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes and
            names, and ``"fts"`` adds names with more or fewer words. Spelling
            corrections never qualify. With no candidate left, the result is
            NO_MATCH.
        prefer_types: Entity types that break a tie, such as
            ``"org.institution"``. An ambiguous result resolves
            when exactly one of the entities that carry the query as a code or
            name has one of these types or a subtype.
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
            resolution is ambiguous, or if ``"best"`` meets an explicit code
            collision or incomplete exact-match evidence.
    """
    with _ActiveResolver() as resolver:
        return resolver.resolve_id(
            text,
            on_ambiguous=on_ambiguous,
            from_system=from_system,
            domain=domain,
            context=context,
            timeout=timeout,
            min_tier=min_tier,
            prefer_types=prefer_types,
        )


@overload
def bulk(
    values: BulkColumn,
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
) -> BulkResult[BulkColumn]: ...


@overload
def bulk(
    values: BulkColumn,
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
) -> BulkColumn: ...


@refuse_arguments(**REMOVED_BULK_ARGUMENTS)
def bulk(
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
    """Resolve a column of values with the active resolver.

    :meth:`Resolver.bulk` describes the policies and the warning.

    Args:
        values: Input collection (list, tuple, dict, pd.Series, pl.Series or
            np.ndarray).
        to: Output of each row, or a fallback list of names. ``None`` (default)
            returns the result of every row.
        domain: Optional domain filter.
        context: Optional resolution context. A Series or a NumPy array has one value
            for each row, and a list is one value for every row.
        from_system: Force code-system for lookup (skips auto-detect).
        on_no_match: Policy for a row without a match: ``"warn"`` (default),
            ``"null"`` or ``"raise"``.
        on_ambiguous: Policy for a row that could mean several entities: ``"warn"``
            (default), ``"null"``, ``"raise"`` or ``"best"``.
        on_no_value: Policy for a match without the output: ``"warn"`` (default),
            ``"null"`` or ``"raise"``.
        on_error: Policy for a row whose lookup failed: ``"raise"`` (default),
            ``"warn"``, ``"null"`` or ``"keep"``.
        fill_value: Text for the rows without a value.
        min_tier: Weakest kind of match to accept: ``"exact"`` or ``"fts"``.
        prefer_types: Entity types that break a tie, such as
            ``"org.institution"``.
        timeout: Time budget in seconds, shared by all rows. Rows not reached in time
            follow ``on_error``.

    Returns:
        :class:`~resolvekit.BulkResult`, or with ``to`` a column of values in the
        shape of the input.
    """
    with _ActiveResolver() as resolver:
        return resolver.bulk(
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
            min_tier=min_tier,
            prefer_types=prefer_types,
            timeout=timeout,
        )


def snap(
    *,
    query: str,
    candidates: list[str],
    max_distance: float = 0.5,
    to: _ResolveTarget = None,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict[str, Any] | None = None,
    timeout: float | None = None,
) -> _OutputValue:
    """Return the closest match from an explicit candidate list.

    Delegates to :meth:`Resolver.snap` with the active resolver.

    Args:
        query: Text to match.
        candidates: Candidate entity IDs or names to match against. One that equals the
            query, letter case and spaces aside, is the answer, even if it names no
            entity.
        max_distance: How loose the match may be, from 0 to 1. A match needs a
            score of at least ``1 - max_distance``. Up to the default, the match
            must also be the answer of :func:`resolve`, or the only candidate among
            the entities that it cannot tell apart. A larger value gives the closest
            candidate although :func:`resolve` would not.
        to: Optional pivot, as in :func:`resolve`. Omit for the candidate. For the
            entity ID, pass ``EntityRecord`` and read ``entity_id``.
        domain: Optional domain filter.
        context: Optional resolution context.
        timeout: Time budget in seconds for the whole call, including the
            candidate labels and the context. ``ResolutionError`` is raised when
            it runs out. ``None`` gives each label and the country name in the
            context the resolver's ``default_timeout``, if it has one, and does
            not limit the search.

    Returns:
        The closest matching candidate as written in *candidates*, or its output
        for ``to``. ``None`` when no candidate is accepted. If several candidates
        name the matched entity, the first of them is returned.
        When the query is a name or code of several candidates, the answer is
        the one :func:`resolve` would choose if only the candidates existed, or
        ``None`` if it would find the query ambiguous. See :meth:`Resolver.snap`.

    Warns:
        ResolvekitWarning: When the query was read by correcting its spelling.

    Raises:
        ResolutionTimeoutError: If ``timeout`` runs out.
        ResolutionError: If the lookup of a candidate label fails.
    """
    with _ActiveResolver() as resolver:
        return resolver.snap(
            query=query,
            candidates=candidates,
            max_distance=max_distance,
            to=to,
            domain=domain,
            context=context,
            timeout=timeout,
        )


@overload
def entities(
    entity_type: str | list[str],
    *,
    as_of: date | str | None = None,
    to: None = None,
) -> list[EntityRecord]: ...
@overload
def entities(
    entity_type: str | list[str],
    *,
    as_of: date | str | None = None,
    to: _TextTarget | _BundledCodeSystem,
) -> list[str | None]: ...
@overload
def entities(
    entity_type: str | list[str],
    *,
    as_of: date | str | None = None,
    to: str,
) -> list[str | int | float | bool | None]: ...
def entities(
    entity_type: str | list[str],
    *,
    as_of: date | str | None = None,
    to: str | None = None,
) -> list[EntityRecord] | list[str | None] | list[str | int | float | bool | None]:
    """Return the entities of a type that are valid today, sorted by ID.

    ``entities("geo.country", to="iso3")`` gives the code of every country. *as_of* lists
    those of another day. See :meth:`Resolver.entities` for the arguments and errors.
    """
    with _ActiveResolver() as resolver:
        return resolver.entities(entity_type, as_of=as_of, to=to)


@refuse_code_arguments
def entity(
    text_or_id: _LookupText | None,
    *,
    domain: str | list[str] | None = None,
    from_system: str | None = None,
) -> EntityRecord | None:
    """Look up a fully hydrated entity by text, ID, or code.

    Delegates to :meth:`Resolver.entity` with the active resolver.

    Args:
        text_or_id: Entity text, ID or code. ``None`` and blank text match nothing.
        domain: Optional domain filter.
        from_system: Match only this exact code system, such as ``"iso2"``.

    Returns:
        :class:`~resolvekit.EntityRecord` if found, ``None`` otherwise.

    Raises:
        UnknownCodeSystemError: If no loaded pack has ``from_system``.
    """
    with _ActiveResolver() as resolver:
        return resolver.entity(text_or_id, domain=domain, from_system=from_system)


def group(
    name: str,
    *,
    source: str | None = None,
    as_of: date | str | None = None,
) -> Group:
    """Return one publisher's definition of a group, with its members.

    ``group("EU").countries(to="iso3")`` gives the member states. Without *source*, a
    name such as "Africa" that several publishers define means the UN's M.49 region.
    The entity ID of a region opens the group that defines it. A list whose source does
    not allow every use gives a ``GroupTermsWarning``. See :meth:`Resolver.group` for the
    arguments and errors.

    The group keeps working after :func:`reset`, because it looks up the active
    resolver when it needs one.
    """
    with _ActiveResolver() as resolver:
        found = resolver.group(name, source=source, as_of=as_of)
    return found._bound(_ActiveResolver)


def groups(
    name: str | None = None,
    *,
    source: str | None = None,
    member: str | None = None,
    as_of: date | str | None = None,
    reuse: Literal["open", "restricted", "unstated"] | None = None,
) -> GroupList:
    """Return the groups that match every argument, or all of them.

    ``groups("Africa")`` compares the definitions of a name, and
    ``groups(member="Kenya")`` lists the groups of a country. *member* also takes a
    publisher's own name or code for a line that is no country. The result is a sequence
    that prints as a table. ``groups(reuse="open")`` lists the groups whose source allows
    any use, with credit at most. This call gives no ``GroupTermsWarning``.
    See :meth:`Resolver.groups` for the arguments and errors.
    """
    with _ActiveResolver() as resolver:
        found = resolver.groups(
            name, source=source, member=member, as_of=as_of, reuse=reuse
        )
    return found._bound(_ActiveResolver)


@overload
def group_of(
    values: str | float | None,
    *,
    source: str,
    as_of: date | str | None = None,
    from_system: str | None = None,
) -> str | None: ...
@overload
def group_of(
    values: list[Any],
    *,
    source: str,
    as_of: Any = None,
    from_system: str | None = None,
) -> list[str | None]: ...
@overload
def group_of(
    values: Any,
    *,
    source: str,
    as_of: Any = None,
    from_system: str | None = None,
) -> Any: ...
def group_of(
    values: Any,
    *,
    source: str,
    as_of: Any = None,
    from_system: str | None = None,
) -> Any:
    """Return the name of the group that holds each value, in one published list.

    ``group_of(df["country"], source="World Bank income groups")`` labels each row with
    its income group. *as_of* takes one date or a column of them. A list whose source
    does not allow every use gives a ``GroupTermsWarning``. A warning names the values
    read by correcting their spelling, and a publisher's code that another member of
    the list has too. In the World Bank's lists, "YUG" and "SUN" mean the country that
    the list had on the date. See :meth:`Resolver.group_of` for the arguments and
    errors.
    """
    with _ActiveResolver() as resolver:
        return resolver.group_of(
            values, source=source, as_of=as_of, from_system=from_system
        )


def modules() -> list[ModuleInfo]:
    """List every module installed in this resolvekit installation.

    Returns the full catalog: bundled modules (always available) plus
    remote modules (``is_available=True`` only when their data is on disk).
    The default resolver leaves out remote modules, available or not. Name them
    in :meth:`Resolver.from_modules` to load them.

    Returns:
        List of :class:`~resolvekit.types.ModuleInfo`, sorted by
        ``module_id``.
    """
    load_core()
    from resolvekit._core.api.modules import modules as _modules

    return _modules()


def download(target: str, *, force: bool = False) -> dict[str, Path]:
    """Download remote module data.

    The default resolver does not load it. Name the modules that you need, as in
    ``Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])``. To use
    them in module-level functions too, pass that resolver to :func:`override`.

    Args:
        target: Module ID (``"geo.cities"``) or domain (``"geo"``)
        force: Re-download even if cached

    Returns:
        Dict of module_id -> cache_path for downloaded modules

    Raises:
        DataPackNotAvailableError: If ``RESOLVEKIT_OFFLINE`` is on.
        DownloadError: If the download fails for any reason.
    """
    load_core()
    from resolvekit._core.download_api import download as _download

    return _download(target, force=force)


def download_all(*, force: bool = False) -> dict[str, Path]:
    """Download all installed remote modules.

    The default resolver does not load them. See :func:`download`.

    Args:
        force: Re-download even if cached

    Returns:
        Dict of module_id -> cache_path for downloaded modules

    Raises:
        DataPackNotAvailableError: If ``RESOLVEKIT_OFFLINE`` is on.
        DownloadError: If the download fails for any reason.
    """
    load_core()
    from resolvekit._core.download_api import download_all as _download_all

    return _download_all(force=force)


def clear_cache(target: str | None = None) -> None:
    """Clear cached module data.

    Args:
        target: Module ID to clear, or None to clear all.
    """
    load_core()
    from resolvekit._core.download_api import clear_cache as _clear_cache

    _clear_cache(target)


@refuse_arguments(confidence_threshold="use min_score=")
def parse(
    text: str,
    *,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict[str, Any] | None = None,
    to: str | list[str] | None = None,
    min_score: float | None = None,
    include_nil: bool = False,
    correct_spelling: bool = False,
    timeout: float | None = None,
) -> ParseResult:
    """Extract and link every pack-known entity mention in ``text``.

    Delegates to the active resolver's
    :meth:`~resolvekit.Resolver.parse`.

    Returns a :class:`~resolvekit.ParseResult` of
    :class:`~resolvekit.ParsedEntity` objects with
    raw-input offsets, score, type, and full ``.resolution.explain()``,
    ordered by ascending start offset.

    Two abstention channels: NIL spans (detected but not linked,
    ``status=NO_MATCH``) appear only with ``include_nil=True``; gate-rejected
    spans (sentinel/short-input/word-boundary) always live on
    ``ParseResult.dropped_spans`` as a debug channel and are never emitted as
    entities.  By default the result holds only resolved entities, so
    ``e.score`` is a float on the common path.

    Cost is ``O(spans x packs x passes x pipeline)``; each span is a full
    pipeline run.  Repeated surfaces of the same entity-type within one call
    hit the query cache; distinct surfaces miss.  When ``to=`` is set, one
    ``get_entity`` hydration per RESOLVED span is added (SQLite point read).
    Use one Resolver per worker thread.

    Args:
        text: Free-text input string.
        domain: Pack(s) to detect over.  ``None`` routes to all available.
        context: Resolution hints (country, as_of, etc.) broadcast to every
            span.
        to: Output pivot applied to each RESOLVED entity (e.g. ``"iso3"``).
            NIL spans get ``output=None``.  Does not collapse the result.
        min_score: Minimum score.  ``None`` accepts every match.
        include_nil: Surface detected spans that were not linked when ``True``.
        correct_spelling: Also find misspelt country names, such as
            "bangladseh". A word of six letters or more may be one edit from the
            name, a word of nine or more two edits, and it must point to one country. Exact mentions always win. Corrected entities have
            ``is_spelling_correction=True``, as do names of any type typed
            without their accents, which need no option.
        timeout: Soft budget in seconds checked between packs and spans.
            ``ParseResult.timed_out`` reports a parse it cut short. ``None``
            means no limit.

    Returns:
        :class:`~resolvekit.ParseResult` with entities
        sorted by start offset and a ``dropped_spans`` debug channel.
    """
    with _ActiveResolver() as resolver:
        return resolver.parse(
            text,
            domain=domain,
            context=context,
            to=to,
            min_score=min_score,
            include_nil=include_nil,
            correct_spelling=correct_spelling,
            timeout=timeout,
        )


def suggest(
    prefix: str,
    *,
    top_k: int = 10,
    domain: str | list[str] | None = None,
    entity_type: str | list[str] | None = None,
    to: str | list[str] | None = None,
    fuzzy: Literal["auto", "always", "never"] = "auto",
    context: ResolutionContext | dict[str, Any] | None = None,
    timeout: float | None = None,
) -> list[SuggestionResult]:
    """Return a ranked typeahead suggestion list for *prefix*.

    Delegates to the active resolver's
    :meth:`~resolvekit.Resolver.suggest`.

    Args:
        prefix: Partial query string (``"unit"`` suggests United States).
        top_k: Maximum suggestions to return; clamped to [1, 100]. Default 10.
        domain: Domain pack filter (e.g. ``"geo"``).
        entity_type: Entity types to return (e.g. ``"geo.country"``), with their
            subtypes. Accepts a single string or list. A type that no loaded
            module has matches nothing, with a ``ResolvekitWarning``.
        to: Output code system, attribute or name variant for ``display`` (e.g.
            ``"iso3"``), or a fallback list. ``None`` (default) gives ``canonical_name``.
        fuzzy: Fuzzy-matching policy: ``"auto"`` (default), ``"always"``,
            or ``"never"``.
        context: Hints for capabilities of your own, as ``{"hints": {...}}``.
        timeout: Per-call time budget in seconds. ``0`` returns ``[]``. ``None``
            falls back to the resolver's ``default_timeout``.

    Returns:
        ``list[SuggestionResult]``, sorted by match quality (best first),
        length at most ``top_k``.
    """
    with _ActiveResolver() as resolver:
        return resolver.suggest(
            prefix,
            top_k=top_k,
            domain=domain,
            entity_type=entity_type,
            to=to,
            fuzzy=fuzzy,
            context=context,
            timeout=timeout,
        )


def warm() -> None:
    """Pre-build all lazily-constructed indexes, blocking until complete.

    Useful for servers and batch jobs that want to ensure full query
    performance before handling the first real request.

    Note: constructing the process default already starts a background
    warm-up (``warm=True`` is the default); call this function when you
    need to block until that warm-up is complete.
    """
    with _ActiveResolver() as resolver:
        resolver.warm()


@refuse_arguments(confidence_threshold="use min_score=")
def parse_bulk(
    values: Any,
    *,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict[str, Any] | None = None,
    to: str | list[str] | None = None,
    min_score: float | None = None,
    include_nil: bool = False,
    correct_spelling: bool = False,
    timeout: float | None = None,
) -> ParseResult:
    """Parse a column of free-text values into a ragged ParseResult.

    Delegates to the active resolver's
    :meth:`~resolvekit.Resolver.parse_bulk`.

    Each row produces zero or more
    :class:`~resolvekit.ParsedEntity` objects.
    ``ParsedEntity.row_idx`` tags the source row (0-based).
    ``.to_dataframe()`` yields the exploded table with columns
    ``[row_idx, surface, entity_id, entity_type, pack_id, status,
    score, start, end, to]``.  No cross-row deduplication.
    Single-threaded.

    Two abstention channels: ``include_nil=True`` surfaces
    detected spans that were not linked as NIL entities; gate-rejected
    spans always land on ``ParseResult.dropped_spans``.

    Cost is ``O(rows x spans x packs x passes x pipeline)``.  When
    ``to=`` is set, one ``get_entity`` hydration per RESOLVED span is added.
    ``None``/NaN rows contribute zero entities (no crash).

    Args:
        values: Text column: ``list``, ``tuple``, ``pd.Series``,
            ``pl.Series``, or ``numpy.ndarray``.
        domain: Pack(s) to detect over.  ``None`` routes to all available.
        context: Resolution hints broadcast to every span in every row.
        to: Output pivot applied to each RESOLVED entity.
        min_score: Minimum score.
        include_nil: Surface detected spans that were not linked when ``True``.
        correct_spelling: Also find misspelt country names, such as
            "bangladseh". A word of six letters or more may be one edit from the
            name, a word of nine or more two edits, and it must point to one country. Exact mentions always win. Corrected entities have
            ``is_spelling_correction=True``, as do names of any type typed
            without their accents, which need no option.
        timeout: Soft budget in seconds shared across all rows. When
            ``ParseResult.timed_out`` is true, later rows may be missing.
            ``None`` means no limit.

    Returns:
        :class:`~resolvekit.ParseResult` with all rows
        concatenated.

    Raises:
        TypeError: If ``values`` is an unsupported type.
    """
    with _ActiveResolver() as resolver:
        return resolver.parse_bulk(
            values=values,
            domain=domain,
            context=context,
            to=to,
            min_score=min_score,
            include_nil=include_nil,
            correct_spelling=correct_spelling,
            timeout=timeout,
        )
