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
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, overload

from resolvekit._lazy import load_core
from resolvekit.core.config import UNSET
from resolvekit.core.config import configure as _configure_core

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from datetime import date

    from resolvekit.core.api.groups import Group, GroupList
    from resolvekit.core.api.modules import ModuleInfo
    from resolvekit.core.api.output_view import OutputView
    from resolvekit.core.api.query.match_policy import MinTier, TypePreference
    from resolvekit.core.api.resolver import Resolver, _ResolveTarget, _ResolveValue
    from resolvekit.core.model import EntityRecord, ResolutionContext
    from resolvekit.core.model.crosswalk import Crosswalk
    from resolvekit.core.parse.result import ParseResult
    from resolvekit.core.util.lookup_input import _LookupText

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_default: Resolver | None = None
_default_pid: int | None = None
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
    global _default, _default_pid, _lock
    _lock = threading.Lock()
    _default = None
    _default_pid = None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_default_after_fork)


def _get_default() -> Resolver:
    """Return the scoped resolver or lazily create the process default.

    After a fork, ``os.register_at_fork(after_in_child=...)`` clears the
    inherited resolver so the child constructs its own.
    """
    global _default, _default_pid
    scoped = _override.get()
    if scoped is not None:
        pid, resolver = scoped
        # A token reset or a copied context can restore a pre-fork binding.
        if pid != os.getpid():
            raise RuntimeError(
                "The active resolver override was inherited across a fork. "
                "Use override() with a resolver constructed in the child."
            )
        return resolver
    if _default is not None:
        return _default
    with _lock:
        if _default is not None:
            return _default
        from resolvekit.core.api.resolver import Resolver

        _default = Resolver.auto()
        _default_pid = os.getpid()
        logger.debug("Resolver initialized for pid %d", _default_pid)
        return _default


@contextmanager
def override(resolver: Resolver) -> Iterator[Resolver]:
    """Temporarily use a caller-owned resolver for module-level lookups.

    Yields the resolver and restores the previous binding on exit. The
    binding follows Python's context variable rules. A forked child must
    supply its own resolver to use lookups inside an inherited scope.

    Raises:
        TypeError: If ``resolver`` is not a :class:`Resolver`.
        RuntimeError: If ``resolver`` is closed.
    """
    from resolvekit.core.api.resolver import Resolver

    if not isinstance(resolver, Resolver):
        raise TypeError("resolver must be a Resolver")
    if resolver._closed:
        raise RuntimeError("Cannot override with a closed Resolver")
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


def _reject_output_settings[**P](configure: Callable[P, None]) -> Callable[P, None]:
    """Name the replacement when a removed output argument is passed."""

    @wraps(configure)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        removed = [name for name in ("default_to", "on_missing") if name in kwargs]
        if removed:
            raise TypeError(
                f"configure() does not take {' or '.join(removed)}. "
                'Use rk.to("iso3"), which returns a view with that output and '
                "also takes on_missing=."
            )
        configure(*args, **kwargs)

    return wrapper


@_reject_output_settings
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
            none, so it never downloads. ``None`` resets to the default (disabled).
            Omitting leaves the current setting unchanged.
        cache_dir: Custom cache directory for remote data packs.
            ``None`` resets to the platform default (removes any custom path).
            Omitting leaves the current setting unchanged.

    Raises:
        TypeError: When ``default_to`` or ``on_missing`` is passed.
    """
    _configure_core(
        auto_download=auto_download,  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        cache_dir=cache_dir,  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    )
    _take_default()


def _take_default() -> Resolver | None:
    """Discard the process default without closing it, and return it."""
    global _default, _default_pid
    with _lock:
        taken, _default, _default_pid = _default, None, None
    return taken


def reset() -> None:
    """Close and discard the process default. Scoped bindings stay in place."""
    if (resolver := _take_default()) is not None:
        resolver.close()


atexit.register(reset)


def to(
    output: str | list[str],
    *,
    on_missing: Literal["raise", "null", "auto"] = "auto",
) -> OutputView:
    """Return an :class:`~resolvekit.core.api.output_view.OutputView` from the active resolver.

    Convenience wrapper around :meth:`Resolver.to` on the active
    resolver.  The view binds *output* as a fixed output spec so every call
    through it returns the configured representation.

    Args:
        output: Target code system, attribute or name variant (e.g. ``"iso3"``,
            ``["iso3", "name"]``, ``"name:fr"``).
        on_missing: Miss policy for the output chain.
            ``"auto"`` (default) = raise for scalar resolve/snap, null +
            ``UserWarning`` for bulk; ``"raise"`` always raises
            ``OutputMissingError``; ``"null"`` always returns ``None``.

    Returns:
        An :class:`~resolvekit.core.api.output_view.OutputView` bound to
        *output*.
    """
    return _get_default().to(output, on_missing=on_missing)


def resolve(
    text: _LookupText | None,
    *,
    to: _ResolveTarget = UNSET,
    as_result: bool = False,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict[str, Any] | None = None,
    from_system: str | None = None,
    include_entity: bool = True,
    timeout: float | None = None,
    min_tier: MinTier | None = None,
    prefer_types: TypePreference = UNSET,
) -> _ResolveValue:
    """Resolve a single text string using the active resolver.

    Module-level ``resolve()`` defaults ``include_entity=True`` so notebook
    users get the rich entity object without an extra call.  Use
    ``Resolver.resolve()`` (``include_entity=False`` default) for pipeline use.

    Args:
        text: The text or code to resolve.  ``str`` is used as-is.
            ``int`` and ``float`` are coerced to string (``840`` → ``"840"``;
            ``840.0`` → ``"840"``), matching the behaviour of :func:`bulk`
            on numeric columns.  ``None`` returns a NO_MATCH result silently.
            ``bool`` and all other types raise ``TypeError``.
        to: Target representation pivot (e.g. ``"iso3"``, ``"name"``).
            Omit or pass ``...`` to use the active resolver's ``default_to``.
            When no default is set, both return a :class:`ResolutionResult`.
            A list of names is a fallback chain that returns the first value the
            entity has. An entity with no value raises
            :class:`~resolvekit.errors.OutputMissingError`.
            Pass ``None`` to always return a raw :class:`ResolutionResult`.
        as_result: Return the full :class:`ResolutionResult` even when a
            default output is configured — the readable equivalent of
            ``to=None``.
        domain: Optional domain pack(s) — ``"geo"`` or ``["geo", "org"]``.
            Only these are searched.
        context: Optional resolution context.
        from_system: Force-disambiguate input as a specific code system.
        include_entity: Populate ``result.entity``. Defaults to ``True``
            at the module level for notebook ergonomics.
        timeout: Maximum seconds to wait.
        min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes and
            names, ``"acronym"`` adds acronym matches and ``"fts"`` adds full-text
            matches. Fuzzy matches and spelling corrections never qualify. With
            no candidate left, the result is NO_MATCH.
        prefer_types: Entity types that break a tie, such as
            ``"org.development_finance_provider"``. An ambiguous result resolves
            when exactly one of the entities that carry the query as a code or
            name has one of these types or a subtype.
            Omit to use the resolver's ``PreferTypes`` capability. ``None``
            leaves ties unbroken.

    Returns:
        A :class:`~resolvekit.ResolutionResult` for an explicit raw request,
        when ``text is None``, or when both the target and configured output
        are absent. An explicit target returns the requested code, attribute,
        or entity record, or ``None`` when nothing matches. A configured output
        returns a string or ``None``.
    """
    effective_to = UNSET if to is ... else to
    return _get_default().resolve(
        text,
        to=effective_to,
        as_result=as_result,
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
            ``float`` are coerced to string (``840`` → ``"840"``;
            ``840.0`` → ``"840"``), matching the behaviour of :func:`bulk`
            on numeric columns.  ``None`` returns ``None`` silently.
            ``bool`` and all other types raise ``TypeError``.
        on_ambiguous: Behavior when multiple entities match.
            - ``"raise"`` (default): raises :class:`AmbiguousResolutionError`.
            - ``"null"``: returns ``None`` on ambiguity.
            - ``"best"``: returns the top candidate's entity_id.
        from_system: Force-disambiguate input as a specific code system
            (e.g. ``"iso2"``).
        domain: Optional domain(s) to route to.
        context: Optional resolution context.
        timeout: Maximum seconds to wait.
        min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes and
            names, ``"acronym"`` adds acronym matches and ``"fts"`` adds full-text
            matches. Fuzzy matches and spelling corrections never qualify. With
            no candidate left, the result is NO_MATCH.
        prefer_types: Entity types that break a tie, such as
            ``"org.development_finance_provider"``. An ambiguous result resolves
            when exactly one of the entities that carry the query as a code or
            name has one of these types or a subtype.
            Omit to use the resolver's ``PreferTypes`` capability. ``None``
            leaves ties unbroken.

    Returns:
        Entity ID string, or None if no match.

    Raises:
        TypeError: If *text* is a ``bool``, ``bytes``, ``list``, or any
            other unsupported type.
        AmbiguousResolutionError: If ``on_ambiguous="raise"`` and the
            resolution is ambiguous.
    """
    return _get_default().resolve_id(
        text,
        on_ambiguous=on_ambiguous,
        from_system=from_system,
        domain=domain,
        context=context,
        timeout=timeout,
        min_tier=min_tier,
        prefer_types=prefer_types,
    )


def bulk(
    *,
    values: Any,
    to: Any = UNSET,
    on_missing: Any = UNSET,
    output: Literal["series", "record", "frame"] = "series",
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict[str, Any] | None = None,
    from_system: str | None = None,
    not_found: Literal["null", "raise"] = "null",
    fill_value: str | None = None,
    on_error: Literal["raise", "null", "keep"] = "raise",
    on_ambiguous: Literal["null", "raise", "best"] = "null",
    crosswalk: Crosswalk | None = None,
    min_tier: MinTier | None = None,
    prefer_types: TypePreference = UNSET,
    timeout: float | None = None,
) -> Any:
    """Bulk resolution using the active resolver.

    Delegates to :meth:`Resolver.bulk` with the active resolver.

    Args:
        values: Input collection (list, pd.Series, pl.Series, np.ndarray,
            or dict — resolves the values and returns a same-keyed dict).
        to: Optional pivot target (same semantics as scalar ``resolve()``,
            including a fallback list).
            Omit to use the active resolver's ``default_to``.
        on_missing: Miss policy override for the default output spec.
            Omit to inherit the resolver's configured ``on_missing`` policy.
            ``"auto"`` (default when using a spec) = raise for scalar
            resolve/snap, null + ``UserWarning`` for bulk; ``"raise"`` raises
            ``OutputMissingError`` on the first missing row; ``"null"``
            returns ``None`` per row.
        domain: Optional domain filter.
        context: Optional resolution context.
        output: Output shape — ``"series"`` (default), ``"record"``
            (Series-of-struct), or ``"frame"`` (DataFrame for pandas/polars
            input, list-of-dict otherwise).  Ignored when ``to`` is a scalar.
        from_system: Force code-system for lookup (skips auto-detect).
        not_found: ``"null"`` (default) → ``None``; ``"raise"`` → raises.
        fill_value: String to write in rows without a match. Cannot be combined
            with ``not_found="raise"``.
        on_error: ``"raise"`` (default), ``"null"``, or ``"keep"``.
        on_ambiguous: ``"null"`` (default), ``"raise"``, or ``"best"``.
        crosswalk: Optional :class:`~resolvekit.Crosswalk` that short-circuits
            resolution for matched values.  Values in the crosswalk bypass
            code-detection, ``on_ambiguous``, ``not_found``, and
            ``from_system`` entirely.  ``rk.IGNORE`` entries yield ``None``
            unconditionally.
        min_tier: Weakest kind of match to accept. ``"exact"`` accepts codes and
            names, ``"acronym"`` adds acronym matches and ``"fts"`` adds full-text
            matches. Fuzzy matches and spelling corrections never qualify. With
            no candidate left, the row is NO_MATCH.
        prefer_types: Entity types that break a tie, such as
            ``"org.development_finance_provider"``. An ambiguous result resolves
            when exactly one of the entities that carry the query as a code or
            name has one of these types or a subtype.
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
        :class:`~resolvekit.core.model.bulk_result.BulkResult` or native
        series/list when a pivot spec is active.
    """
    effective_to = UNSET if to is ... else to
    effective_on_missing = UNSET if on_missing is ... else on_missing
    return _get_default().bulk(
        values=values,
        to=effective_to,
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
        min_tier=min_tier,
        prefer_types=prefer_types,
        timeout=timeout,
    )


def snap(
    *,
    query: str,
    candidates: list[str],
    max_distance: float = 0.5,
    to: Any = UNSET,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict[str, Any] | None = None,
    timeout: float | None = None,
) -> Any:
    """Return the closest match from an explicit candidate list.

    Delegates to :meth:`Resolver.snap` with the active resolver.

    Args:
        query: Text to match.
        candidates: Candidate entity IDs or names to match against.
        max_distance: Confidence floor; below this threshold returns ``None``.
            Up to the default, an inexact match faces a further check. It passes
            when the query equals one of the candidate's names. Any other query
            must resemble one of those names or lead to the candidate in an
            unrestricted search, and must not exactly name an entity outside
            *candidates*. A larger value accepts looser matches.
        to: Optional pivot (same semantics as :func:`resolve`).
            Omit to use the active resolver's ``default_to``.
        domain: Optional domain filter.
        context: Optional resolution context.
        timeout: Time budget in seconds for the whole call, including the
            candidate labels and the context. ``ResolutionError`` is raised when
            it runs out. ``None`` gives each label and the country name in the
            context the resolver's ``default_timeout``, if it has one, and does
            not limit the search.

    Returns:
        The closest matching candidate (entity_id by default, pivoted when a
        default spec is set, or pivoted via ``to``), or ``None`` when no
        candidate is accepted.

    Raises:
        ResolutionError: If ``timeout`` runs out, or the lookup of a candidate
            label fails.
    """
    effective_to = UNSET if to is ... else to
    return _get_default().snap(
        query=query,
        candidates=candidates,
        max_distance=max_distance,
        to=effective_to,
        domain=domain,
        context=context,
        timeout=timeout,
    )


def entity(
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

    Delegates to :meth:`Resolver.entity` with the active resolver.

    Returns:
        :class:`~resolvekit.EntityRecord` if found, ``None`` otherwise.

    Raises:
        ValueError: If more than one code-system kwarg is provided, or both
            ``text_or_id`` and a code-system kwarg.
        UnknownCodeSystemError: If no loaded pack has the code system of the
            kwarg.
    """
    return _get_default().entity(
        text_or_id,
        alpha_2=alpha_2,
        alpha_3=alpha_3,
        numeric=numeric,
        iso2=iso2,
        iso3=iso3,
        dcid=dcid,
        domain=domain,
        **code_kwargs,
    )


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
    found = _get_default().group(name, source=source, as_of=as_of)
    return found._bound(_get_default)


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
    found = _get_default().groups(
        name, source=source, member=member, as_of=as_of, reuse=reuse
    )
    return found._bound(_get_default)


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
    return _get_default().group_of(
        values, source=source, as_of=as_of, from_system=from_system
    )


def modules() -> list[ModuleInfo]:
    """List every module installed in this resolvekit installation.

    Returns the full catalog: bundled modules (always available) plus
    remote modules (``is_available=True`` only when their data is on disk).
    The default resolver leaves out remote modules, available or not. Name them
    in :meth:`Resolver.from_modules` to load them.

    Returns:
        List of :class:`~resolvekit.core.api.modules.ModuleInfo`, sorted by
        ``module_id``.
    """
    load_core()
    from resolvekit.core.api.modules import modules as _modules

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
    """
    load_core()
    from resolvekit.core.download_api import download as _download

    return _download(target, force=force)


def download_all(*, force: bool = False) -> dict[str, Path]:
    """Download all installed remote modules.

    The default resolver does not load them. See :func:`download`.

    Args:
        force: Re-download even if cached

    Returns:
        Dict of module_id -> cache_path for downloaded modules
    """
    load_core()
    from resolvekit.core.download_api import download_all as _download_all

    return _download_all(force=force)


def clear_cache(target: str | None = None) -> None:
    """Clear cached module data.

    Args:
        target: Module ID to clear, or None to clear all.
    """
    load_core()
    from resolvekit.core.download_api import clear_cache as _clear_cache

    _clear_cache(target)


def parse(
    text: str,
    *,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict[str, Any] | None = None,
    to: str | list[str] | None = None,
    confidence_threshold: float | None = None,
    include_nil: bool = False,
    correct_spelling: bool = False,
    timeout: float | None = None,
) -> ParseResult:
    """Extract and link every pack-known entity mention in ``text``.

    Delegates to the active resolver's
    :meth:`~resolvekit.core.api.resolver.Resolver.parse`.

    Returns a :class:`~resolvekit.core.parse.result.ParseResult` of
    :class:`~resolvekit.core.parse.result.ParsedEntity` objects with
    raw-input offsets, confidence, type, and full ``.resolution.explain()``,
    ordered by ascending start offset.

    Two abstention channels: NIL spans (detected but below threshold,
    ``status=NO_MATCH``) appear only with ``include_nil=True``; gate-rejected
    spans (sentinel/short-input/word-boundary) always live on
    ``ParseResult.dropped_spans`` as a debug channel and are never emitted as
    entities.  By default the result holds only resolved entities, so
    ``e.confidence`` is a float on the common path.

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
        confidence_threshold: Minimum confidence.  ``None`` uses
            each pack's built-in threshold.
        include_nil: Surface detected-but-below-threshold spans when ``True``.
        correct_spelling: Also find misspelt country names, such as
            "bangladseh". A word of six letters or more may be one edit from the
            name, a word of nine or more two edits, and it must point to one country. Exact mentions always win. Corrected entities have
            ``is_spelling_correction=True``, as do names of any type typed
            without their accents, which need no option.
        timeout: Soft budget in seconds checked between packs and spans.
            ``ParseResult.timed_out`` reports a parse it cut short. ``None``
            means no limit.

    Returns:
        :class:`~resolvekit.core.parse.result.ParseResult` with entities
        sorted by start offset and a ``dropped_spans`` debug channel.
    """
    return _get_default().parse(
        text,
        domain=domain,
        context=context,
        to=to,
        confidence_threshold=confidence_threshold,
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
    context: ResolutionContext | dict[str, Any] | None = None,
    to: str | list[str] | None = None,
    fuzzy: Literal["auto", "always", "never"] = "auto",
    timeout: float | None = None,
) -> list:
    """Return a ranked typeahead suggestion list for *prefix*.

    Delegates to the active resolver's
    :meth:`~resolvekit.core.api.resolver.Resolver.suggest`.

    Args:
        prefix: Partial query string (e.g. ``"unit"`` → United States, …).
        top_k: Maximum suggestions to return; clamped to [1, 100]. Default 10.
        domain: Domain pack filter (e.g. ``"geo"``).
        entity_type: Sub-type filter within a domain (e.g. ``"geo.country"``).
            Accepts a single string or list.
        context: Resolution hints, as a ``ResolutionContext`` or a plain ``dict``.
            Dict shorthand keys: ``country`` (ISO alpha-2/alpha-3 or a country
            name like ``"France"``), ``entity_types``, ``parent_ids``,
            ``languages``, ``attributes`` (pack-specific escape hatch), and
            ``as_of``. An empty dict is treated as no context. Unknown keys raise
            ``UnknownContextKeyError`` listing the valid keys.
            context is validated for shape but does not yet affect suggest ranking.
        to: Output code system or name variant for ``display`` (e.g. ``"iso3"``),
            or a fallback list. ``None`` (default) renders ``display`` with the
            resolver's ``default_to``, or with ``canonical_name`` when it has
            none.
        fuzzy: Fuzzy-matching policy: ``"auto"`` (default), ``"always"``,
            or ``"never"``.
        timeout: Per-call time budget in seconds. ``0`` returns ``[]``. ``None``
            falls back to the resolver's ``default_timeout``.

    Returns:
        ``list[SuggestionResult]``, sorted by match quality (best first),
        length at most ``top_k``.
    """
    return _get_default().suggest(
        prefix,
        top_k=top_k,
        domain=domain,
        entity_type=entity_type,
        context=context,
        to=to,
        fuzzy=fuzzy,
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
    _get_default().warm()


def parse_bulk(
    *,
    values: Any,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict[str, Any] | None = None,
    to: str | list[str] | None = None,
    confidence_threshold: float | None = None,
    include_nil: bool = False,
    correct_spelling: bool = False,
    timeout: float | None = None,
) -> ParseResult:
    """Parse a column of free-text values into a ragged ParseResult.

    Delegates to the active resolver's
    :meth:`~resolvekit.core.api.resolver.Resolver.parse_bulk`.

    Each row produces zero or more
    :class:`~resolvekit.core.parse.result.ParsedEntity` objects.
    ``ParsedEntity.row_idx`` tags the source row (0-based).
    ``.to_dataframe()`` yields the exploded table with columns
    ``[row_idx, surface, entity_id, entity_type, pack_id, status,
    confidence, start, end, to]``.  No cross-row deduplication.
    Single-threaded.

    Two abstention channels: ``include_nil=True`` surfaces
    detected-but-below-threshold spans as NIL entities; gate-rejected
    spans always land on ``ParseResult.dropped_spans``.

    Cost is ``O(rows x spans x packs x passes x pipeline)``.  When
    ``to=`` is set, one ``get_entity`` hydration per RESOLVED span is added.
    ``None``/NaN rows contribute zero entities (no crash).

    Args:
        values: Text column — ``list``, ``tuple``, ``pd.Series``,
            ``pl.Series``, or ``numpy.ndarray``.
        domain: Pack(s) to detect over.  ``None`` routes to all available.
        context: Resolution hints broadcast to every span in every row.
        to: Output pivot applied to each RESOLVED entity.
        confidence_threshold: Minimum confidence.
        include_nil: Surface detected-but-below-threshold spans when ``True``.
        correct_spelling: Also find misspelt country names, such as
            "bangladseh". A word of six letters or more may be one edit from the
            name, a word of nine or more two edits, and it must point to one country. Exact mentions always win. Corrected entities have
            ``is_spelling_correction=True``, as do names of any type typed
            without their accents, which need no option.
        timeout: Soft budget in seconds shared across all rows. When
            ``ParseResult.timed_out`` is true, later rows may be missing.
            ``None`` means no limit.

    Returns:
        :class:`~resolvekit.core.parse.result.ParseResult` with all rows
        concatenated.

    Raises:
        TypeError: If ``values`` is an unsupported type.
    """
    return _get_default().parse_bulk(
        values=values,
        domain=domain,
        context=context,
        to=to,
        confidence_threshold=confidence_threshold,
        include_nil=include_nil,
        correct_spelling=correct_spelling,
        timeout=timeout,
    )
