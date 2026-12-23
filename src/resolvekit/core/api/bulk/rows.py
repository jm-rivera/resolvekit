"""``_bulk_dispatch`` — batch resolution with native-shape dispatch.

Returns the user's native shape directly when ``to=`` is a scalar pivot or
a spec is active with ``output="series"``, or a
:class:`~resolvekit.core.model.bulk_result.BulkResult` otherwise.

The public surface lives at :func:`resolvekit.bulk` (convenience layer) and
:meth:`Resolver.bulk`; both delegate here.
"""

from __future__ import annotations

import math
import time
import warnings
import weakref
from collections.abc import Callable, Hashable
from typing import TYPE_CHECKING, Any, cast

from resolvekit.core.api.bulk.native import (
    _assemble_native,
    _capture_input,
    _is_per_row_value,
    _to_plain_list,
)
from resolvekit.core.api.output_spec import UNSET as _UNSET
from resolvekit.core.api.output_spec import (
    OutputSpec,
    _invalid_policy,
    apply_output,
    check_on_missing,
)
from resolvekit.core.api.query.codes import select_ambiguous_candidate
from resolvekit.core.api.query.context import (
    _prepare_context,
    _validate_context_keys,
    _with_resolved_country,
    coerce_context,
)
from resolvekit.core.api.query.match_policy import MatchPolicy
from resolvekit.core.errors import (
    CrosswalkError,
    ResolutionError,
    UnknownCodeSystemError,
    _matcher_hint,
    _resolution_error,
)
from resolvekit.core.linking.exact_code import check_deadline
from resolvekit.core.model import (
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.model.crosswalk import _MISSING, Crosswalk
from resolvekit.core.model.entity_attributes import (
    dispatch_pivot,
    validate_pivot_target,
)
from resolvekit.core.model.result import ReasonCode
from resolvekit.core.util.lookup_input import coerce_lookup_input

if TYPE_CHECKING:
    from resolvekit.core.model.matcher_answers import RowAnswers

# Resolver._ask_matchers, passed only when the resolver has custom matchers.
type _AskMatchers = Callable[[list[tuple[str, Any, Any]]], list[RowAnswers | None]]


def _validate_row_policies(
    *, on_error: str, on_ambiguous: str, on_missing: str = "auto"
) -> None:
    """Check policy names before capturing inputs or building lazy expressions."""
    if on_error not in {"raise", "null", "keep"}:
        raise _invalid_policy("on_error", on_error, ("raise", "null", "keep"))
    if on_ambiguous not in {"raise", "null", "best"}:
        raise _invalid_policy("on_ambiguous", on_ambiguous, ("raise", "null", "best"))
    if on_missing not in {"raise", "null", "auto"}:
        raise _invalid_policy("on_missing", on_missing, ("raise", "null", "auto"))


def _context_has_per_row_value(context: Any) -> bool:
    """Return True when *context* is a dict carrying any per-row (Series/list/array) value.

    Such a context bypasses eager coercion and the uniform-context dedup path,
    using the per-row context keys in the resolver loop.
    """
    return isinstance(context, dict) and any(
        _is_per_row_value(v) for v in context.values()
    )


def _extract_scalar_list(v: Any, n: int, key: str) -> list[Any]:
    """Extract a Python list of length *n* from a per-row context value *v*.

    Raises ``ValueError`` when the length differs from *n*.
    """
    values = _to_plain_list(v)
    if len(values) != n:
        raise ValueError(f"context[{key!r}] length {len(values)} != {n}")
    return values


def _context_columns(
    context: dict[str, Any], n: int
) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    _validate_context_keys(context)
    fixed = {}
    columns = {}
    for key, value in context.items():
        if _is_per_row_value(value):
            columns[key] = _extract_scalar_list(value, n, key)
        else:
            # Row memoization assumes one stable set of fixed hints per call.
            fixed[key] = value.copy() if isinstance(value, (dict, set)) else value
    return fixed, columns


def _typed_key(value: Any) -> Any:
    """Fingerprint typed context input without conflating null and strings."""
    value_type = type(value)
    if value_type in (str, int, float, bool, type(None)):
        return value_type, value
    if isinstance(value, dict):
        data = frozenset((key, _typed_key(item)) for key, item in value.items())
    elif isinstance(value, (set, frozenset)):
        data = frozenset(_typed_key(item) for item in value)
    elif isinstance(value, (list, tuple)):
        data = tuple(_typed_key(item) for item in value)
    elif callable(getattr(value, "tolist", None)):
        # numpy arrays and scalars: key as the plain list they convert to.
        data = _typed_key(value.tolist())
    else:
        try:
            hash(value)
        except TypeError:
            # The value lives for the whole call, so its id cannot be reused
            # by another cell.
            data = ("unhashable", id(value))
        else:
            data = value
    return value_type, data


def _apply_not_found(
    result: ResolutionResult,
    original: str,
    not_found: str,
    on_ambiguous: str,
) -> Any:
    """Convert a ResolutionResult to the caller's desired value.

    Returns ``None`` for no-match / ambiguous (per the contracts), the
    original string for ``on_error="keep"``, or the entity pivot value
    when resolved.
    """
    if result.status == ResolutionStatus.RESOLVED:
        return result  # pivot applied later

    if result.status == ResolutionStatus.AMBIGUOUS:
        candidate = select_ambiguous_candidate(result, on_ambiguous)
        if candidate is None:
            return None
        displayed = result.model_copy(
            update={
                "status": ResolutionStatus.RESOLVED,
                "entity_id": candidate.entity_id,
                "pack_id": candidate.pack_id or result.pack_id,
                "match_tier": candidate.match_tier,
                "is_spelling_correction": candidate.is_spelling_correction,
            }
        )
        displayed._raw_decision = result
        return displayed

    # NO_MATCH or ERROR
    if not_found == "raise":
        raise ResolutionError(
            status=result.status,
            candidates=(),
            message=f"no match for {original!r}",
            hint=_matcher_hint(result),
        )
    if not_found == "null":
        return None
    return not_found  # literal sentinel string


def _pivot_result(
    result: ResolutionResult,
    to: Any,
    *,
    spec: OutputSpec | None,
    on_missing: str = "auto",
    known_systems: frozenset[str] | None = None,
) -> Any:
    """Apply pivoting when *result* is RESOLVED; else return as-is.

    On the **spec path** (``spec is not None``), calls ``apply_output`` with
    ``scalar=False`` — per-entity misses return ``None`` and never raise
    (batch-safe).  When the spec carries ``on_missing="raise"``, ``apply_output``
    raises ``OutputMissingError`` on the first wholly-missing entity; the
    exception propagates out, aborting the batch.

    On the **explicit-to path** (``spec is None``), calls ``dispatch_pivot``
    with selective ``UnknownCodeSystemError`` handling — a typo'd code system
    still surfaces loudly (every row would silently return None otherwise).
    When ``to`` is a *known* code system but this entity simply lacks it,
    ``on_missing`` governs the outcome: ``"auto"`` / ``"null"`` → ``None``;
    ``"raise"`` re-raises.  Per-entity misses on non-code pivots return None.
    """
    if result.status != ResolutionStatus.RESOLVED or result.entity is None:
        return None

    if spec is not None:
        # Spec path: apply_output handles the full chain + on_missing policy.
        # scalar=False → "auto" resolves to null; explicit "raise" still raises.
        return apply_output(result.entity, spec, scalar=False)

    try:
        return dispatch_pivot(result.entity, to)
    except UnknownCodeSystemError:
        # Distinguish a resolved-entity-lacking-a-code (output miss, governed by
        # on_missing) from a genuine typo/unknown system (always raises loudly).
        if (
            isinstance(to, str)
            and known_systems is not None
            and to in known_systems
            and on_missing != "raise"
        ):
            return None  # known system, this entity just lacks it
        raise  # genuine typo or unknown system: surface loudly


def _crosswalk_results(
    items: list[Any], crosswalk: Crosswalk, resolver: Any
) -> dict[str, ResolutionResult]:
    results: dict[str, ResolutionResult] = {}
    seen: set[str] = set()
    offenders: list[str] = []
    for item in items:
        try:
            text = coerce_lookup_input(item)
        except TypeError:
            continue
        if text is None or text in seen:
            continue
        seen.add(text)
        hit = crosswalk._get(text)
        if hit is _MISSING:
            continue
        if hit is None:
            results[text] = ResolutionResult(
                status=ResolutionStatus.NO_MATCH,
                query_text=text,
                reasons=(ReasonCode.SENTINEL_BLOCKED,),
            )
            results[text]._explanation_source = "crosswalk_ignore"
            continue
        entity_id = cast("str", hit)
        entity = resolver._runner.get_entity(entity_id)
        if entity is None:
            offenders.append(entity_id)
            results[text] = ResolutionResult(
                status=ResolutionStatus.NO_MATCH,
                query_text=text,
                reasons=(ReasonCode.SENTINEL_BLOCKED,),
            )
        else:
            results[text] = ResolutionResult(
                status=ResolutionStatus.RESOLVED,
                entity_id=entity_id,
                entity=entity,
                query_text=text,
                reasons=(ReasonCode.EXACT_CODE_MATCH,),
            )
        results[text]._explanation_source = "crosswalk"
    if crosswalk.strict and offenders:
        raise CrosswalkError(offenders)
    return results


def _ask_ahead(
    ask: _AskMatchers,
    items: list[Any],
    *,
    domains: frozenset[str] | None,
    reviewed: dict[str, ResolutionResult],
    row_context: Callable[[int], tuple[Any, Any]] | None,
    fixed_context: Any,
) -> dict[Hashable, RowAnswers | None]:
    """Ask the custom matchers about every distinct row, keyed as in the row loop.

    A row that cannot be prepared is left out. The row loop reports its error.
    """
    rows: dict[Hashable, tuple[str, Any, Any]] = {}
    for index, item in enumerate(items):
        try:
            text = coerce_lookup_input(item)
            if text is None or text in reviewed:
                continue
            if row_context is None:
                rows.setdefault(text, (text, fixed_context, domains))
            else:
                context, context_key = row_context(index)
                rows.setdefault((text, context_key), (text, context, domains))
        except Exception:
            continue
    return dict(zip(rows, ask(list(rows.values())), strict=True))


def _resolve_rows(
    *,
    resolver: Any,
    items: list[Any],
    domains: frozenset[str] | None,
    from_system: str | None,
    context: Any,
    columns: dict[str, list[Any]] | None,
    include_entity: bool,
    on_error: str,
    crosswalk: Crosswalk | None,
    ask_matchers: _AskMatchers | None = None,
    policy: MatchPolicy | None = None,
) -> tuple[list[ResolutionResult], list[Any], list[int | None], ResolutionResult]:
    ref = weakref.ref(resolver)
    missing = ResolutionResult(
        status=ResolutionStatus.NO_MATCH, reasons=(ReasonCode.INVALID_QUERY,)
    )._bind_explanation(ref, source="missing_input")
    timeout = resolver._lookup_timeout(None)
    fixed_context, country_name = (
        _prepare_context(context) if columns is None else (None, None)
    )
    if country_name is not None and (timeout is None or ask_matchers is not None):
        assert fixed_context is not None
        fixed_context = _with_resolved_country(
            fixed_context,
            country_name,
            resolver,
            # The matchers need the context before any row has a time budget.
            None if timeout is None else math.inf,
        )
        country_name = None
    typed_contexts: dict[Any, tuple[Any, Any]] = {}
    reviewed = (
        _crosswalk_results(items, crosswalk, resolver) if crosswalk is not None else {}
    )

    def typed_context(row_index: int, deadline: float | None) -> tuple[Any, Any]:
        assert columns is not None
        # The fixed hints and column order apply to all rows in the batch.
        signature = tuple(_typed_key(values[row_index]) for values in columns.values())
        if signature not in typed_contexts:
            raw_context = context | {
                field: values[row_index] for field, values in columns.items()
            }
            validated = coerce_context(
                raw_context, resolver=resolver, deadline=deadline
            )
            check_deadline(deadline)
            validated_key = validated._cache_key() if validated is not None else ()
            typed_contexts[signature] = (validated, validated_key)
        return typed_contexts[signature]

    # Time in a matcher is not charged to a row, so it ends before the first one.
    asked = (
        _ask_ahead(
            ask_matchers,
            items,
            domains=domains,
            reviewed=reviewed,
            row_context=None
            if columns is None
            else lambda index: typed_context(index, math.inf),
            fixed_context=fixed_context,
        )
        if ask_matchers is not None
        else {}
    )
    seen: dict[str | tuple[str, Any], int] = {}
    results: list[ResolutionResult] = []
    originals: list[Any] = []
    indexer: list[int | None] = []

    options = {} if policy is None else {"policy": policy}
    records: dict[tuple[str | None, str], Any] | None = (
        {} if include_entity and timeout is None else None
    )
    fixed = columns is None and timeout is None
    for row_index, original in enumerate(items):
        if fixed and type(original) is str:
            prior = seen.get(original)
            if prior is not None:
                indexer.append(prior)
                continue
        deadline = time.monotonic() + timeout if timeout is not None else None
        text = None
        key = None
        resolving_fixed_country = False
        in_scope = False
        try:
            text = (
                original if isinstance(original, str) else coerce_lookup_input(original)
            )
            if text is None:
                indexer.append(None)
                continue
            row_context = fixed_context
            key = text
            if columns is not None:
                row_context, context_key = typed_context(row_index, deadline)
                key = (text, context_key)
            in_scope = country_name is None
            review_result = reviewed.get(text) if reviewed else None
            if deadline is not None and review_result is None:
                check_deadline(deadline)
            prior = seen.get(key) if not fixed or type(original) is not str else None
            if prior is not None:
                indexer.append(prior)
                continue
            if review_result is not None:
                result = review_result._bind_explanation(
                    ref, source=review_result._explanation_source
                )
            else:
                if country_name is not None:
                    assert fixed_context is not None
                    resolving_fixed_country = True
                    fixed_context = _with_resolved_country(
                        fixed_context, country_name, resolver, deadline
                    )
                    resolving_fixed_country = False
                    country_name = None
                    row_context = fixed_context
                    in_scope = True
                result = resolver._resolve_inner(
                    text,
                    normalized_domain=domains,
                    context=row_context,
                    include_entity=include_entity,
                    timeout=timeout,
                    from_system=from_system,
                    deadline=deadline,
                    _self_ref=ref,
                    records=records,
                    **options,
                    **({"matcher_answers": asked.get(key)} if asked else {}),
                )
        except Exception as exc:
            if ask_matchers is not None and isinstance(exc, UnknownCodeSystemError):
                raise  # The matcher names a code system that no domain has.
            if (resolving_fixed_country or on_error == "raise") and not isinstance(
                exc, TimeoutError
            ):
                raise
            if isinstance(exc, TimeoutError):
                reason = ReasonCode.TIMEOUT
            elif text is None:
                reason = ReasonCode.INVALID_INPUT_TYPE
            else:
                reason = ReasonCode.INTERNAL_ERROR
            result = ResolutionResult(
                status=ResolutionStatus.ERROR, query_text=text, reasons=(reason,)
            )._bind_explanation(
                ref, source="timeout" if reason == ReasonCode.TIMEOUT else "row_error"
            )
        if result.status is ResolutionStatus.ERROR and in_scope:
            # Record the scope a raised or returned failure belongs to, so review
            # can compare it with rows of the same text resolved elsewhere.
            result = result.model_copy()._bind_explanation(
                ref,
                domain=domains,
                context=row_context,
                timeout=result._resolve_timeout,
                source=result._explanation_source or "row_error",
            )
            result._failed_in_scope = True
        if result.status is ResolutionStatus.ERROR and on_error == "raise":
            raise _resolution_error(text or "", result)
        if result.status is not ResolutionStatus.ERROR and key is not None:
            seen[key] = len(results)
        indexer.append(len(results))
        results.append(result)
        originals.append(original)

    return results, originals, indexer, missing


def _assemble_output(
    *,
    indexer: list[int | None],
    record_output: bool,
    unique_results: list[ResolutionResult],
    originals: list[Any],
    missing: ResolutionResult,
    to: Any,
    spec: OutputSpec | None,
    not_found: str,
    on_ambiguous: str,
    on_error: str,
    resolver: Any,
    on_missing: str = "auto",
    known_systems: frozenset[str] | None = None,
) -> tuple[list[Any], list[ResolutionResult]]:
    """Apply not_found / on_ambiguous contracts, pivot, and broadcast to original order.

    Returns ``(out_values, out_source)``.  Entity fetches for ``on_ambiguous="best"``
    happen per-unique (not per-broadcast), so each entity is fetched at most once.

    When ``spec`` is set, pivoting goes through ``apply_output`` (batch-safe:
    per-entity misses return None unless ``on_missing="raise"`` in the spec).
    Otherwise uses ``dispatch_pivot`` with selective ``UnknownCodeSystemError``
    handling: typos still raise; a known system absent from this entity honours
    ``on_missing``.
    """
    pivoting = spec is not None or to is not None

    unique_out: list[Any] = []  # pivot result per unique (len == len(uniques))
    for i, r in enumerate(unique_results):
        if r._explanation_source == "crosswalk_ignore":
            # IGNORE entry bypasses _apply_not_found, so not_found="raise" never fires.
            unique_out.append(None)
            continue
        if r.status is ResolutionStatus.ERROR:
            unique_out.append(originals[i] if on_error == "keep" else None)
            continue
        coerced = _apply_not_found(
            r, r.query_text or str(originals[i]), not_found, on_ambiguous
        )
        if coerced is None or isinstance(coerced, str):
            unique_out.append(coerced)
        elif hasattr(coerced, "status"):
            # When on_ambiguous="best" promotes an AMBIGUOUS result, the synthetic
            # RESOLVED result has entity_id set but entity=None.  Fetch the entity
            # lazily so that pivot dispatch works correctly.
            if pivoting and coerced.entity is None and coerced.entity_id is not None:
                fetched = resolver._code_lookup.get_entity(
                    coerced.pack_id, coerced.entity_id
                )
                if fetched is not None:
                    coerced = coerced.model_copy(update={"entity": fetched})
            value = (
                _pivot_result(
                    coerced,
                    to,
                    spec=spec,
                    on_missing=on_missing,
                    known_systems=known_systems,
                )
                if pivoting
                else coerced
            )
            # Project models to IDs once per decision, before repeating rows.
            # Kept error inputs bypass projection and retain their identity.
            if record_output and isinstance(value, ResolutionResult):
                value = value.entity_id
            unique_out.append(value)
        else:
            unique_out.append(coerced)

    # Broadcast the display value and the original decision independently.
    out_values = [unique_out[i] if i is not None else None for i in indexer]
    out_source = [unique_results[i] if i is not None else missing for i in indexer]
    return out_values, out_source


def _bulk_dispatch(
    *,
    resolver: Any,
    values: Any,
    to: Any = _UNSET,
    output: str,
    domain: str | list[str] | None,
    context: Any,
    from_system: str | None,
    not_found: str,
    on_error: str,
    on_ambiguous: str,
    output_spec: OutputSpec | None = None,
    on_missing: str = "auto",
    crosswalk: Crosswalk | None = None,
    ask_matchers: _AskMatchers | None = None,
    policy: MatchPolicy | None = None,
) -> Any:
    """Core implementation shared by ``Resolver.bulk()`` and ``resolvekit.bulk()``.

    Args:
        resolver: The resolver instance (duck-typed).
        values: Batch of input values (list, tuple, pd.Series, pl.Series, or ndarray).
        to: Explicit pivot target.  ``UNSET`` (default) activates ``output_spec``
            when set.  ``None`` forces raw ``ResolutionResult`` output.
        output: Return shape — ``"series"``, ``"record"``, or ``"frame"``.
        domain: Domain filter forwarded to resolver.
        context: Resolution context forwarded to resolver.
        from_system: Source code system forwarded to resolver.
        not_found: Policy for NO_MATCH rows (``"null"``, ``"raise"``, or a literal).
        on_error: Policy for ERROR rows (``"null"`` or ``"raise"``).
        on_ambiguous: Policy for AMBIGUOUS rows (``"null"``, ``"raise"``, or ``"best"``).
        output_spec: Compiled ``OutputSpec`` for the default-output path.  Ignored
            when ``to`` is not ``UNSET``.
        on_missing: ``"auto"`` (default) — resolves to null for bulk.  ``"raise"``
            raises ``OutputMissingError`` on the spec path or re-raises
            ``UnknownCodeSystemError`` on the explicit-to path when the entity
            lacks a known code system.  ``"null"`` forces null silently.  On the
            explicit-to path, governs resolved-entities-lacking-a-code (output
            misses); genuine typos / unknown systems always raise regardless.
        crosswalk: Optional :class:`~resolvekit.core.model.crosswalk.Crosswalk`
            mapping.  Matched values bypass code-detection and name resolution
            entirely; IGNORE entries map unconditionally to ``None``.
        ask_matchers: Asks the resolver's custom matchers about many rows. ``None``
            when it has none, or when ``from_system`` is set.
        policy: The call's ``min_tier`` and type preference.  Applied to every
            row the resolver decides, before the ``on_ambiguous`` policy.
    """
    if output not in {"series", "record", "frame"}:
        raise ValueError(
            f"output={output!r} is not valid; "
            "expected one of 'series', 'record', 'frame'"
        )
    _validate_row_policies(
        on_error=on_error, on_ambiguous=on_ambiguous, on_missing=on_missing
    )

    batch = _capture_input(values)

    # Pivot detection: explicit to= (not UNSET/None) vs. spec path (UNSET + output_spec).
    has_pivot = to is not _UNSET and to is not None
    spec_active = to is _UNSET and output_spec is not None

    # When pivoting (either path), we need entities hydrated.
    include_entity_for_call = has_pivot or spec_active

    # Build the effective spec for this call.
    # On the spec path, honour the per-call on_missing override. The chain is
    # already validated; construct a new frozen OutputSpec directly.
    effective_spec: OutputSpec | None = None
    if spec_active and output_spec is not None:
        if on_missing != output_spec.on_missing:
            effective_spec = OutputSpec(
                chain=output_spec.chain,
                on_missing=check_on_missing(on_missing),
            )
        else:
            effective_spec = output_spec

    domains = resolver._validate_lookup_options(domain, from_system)
    if has_pivot:
        validate_pivot_target(to)
    columns = None
    if _context_has_per_row_value(context):
        if crosswalk is not None:
            raise ValueError(
                "crosswalk= is not supported together with per-row context; "
                "remove either crosswalk= or the per-row context column(s)"
            )
        context, columns = _context_columns(context, len(batch.items))

    unique_results, originals, indexer, missing = _resolve_rows(
        resolver=resolver,
        items=batch.items,
        domains=domains,
        from_system=from_system,
        context=context,
        columns=columns,
        include_entity=include_entity_for_call,
        on_error=on_error,
        crosswalk=crosswalk,
        ask_matchers=ask_matchers,
        policy=policy,
    )
    out_values, out_source = _assemble_output(
        record_output=output in {"record", "frame"},
        indexer=indexer,
        unique_results=unique_results,
        originals=originals,
        missing=missing,
        to=to if has_pivot else None,
        spec=effective_spec,
        not_found=not_found,
        on_ambiguous=on_ambiguous,
        on_error=on_error,
        resolver=resolver,
        on_missing=on_missing,
        known_systems=resolver.code_systems() if has_pivot else None,
    )

    # After assembling values, check whether every RESOLVED row came back None.
    # Warn only when the column is wholly empty among resolved rows — a partial
    # miss (some resolved rows have a value) is not warned.
    if spec_active and effective_spec is not None:
        n_resolved = n_missing = 0
        for r, v in zip(out_source, out_values, strict=True):
            if r.status == ResolutionStatus.RESOLVED:
                n_resolved += 1
                if v is None:
                    n_missing += 1
        if n_resolved > 0 and n_missing == n_resolved:
            chain_repr = [t.raw for t in effective_spec.chain]
            # stacklevel=4 points at Resolver.bulk for the direct path;
            # the module-level resolvekit.bulk convenience adds one more frame.
            warnings.warn(
                f"default output {chain_repr!r}: {n_missing} resolved value(s) "
                f"had no output (column wholly empty among resolved rows)",
                UserWarning,
                stacklevel=4,
            )

    return _assemble_native(
        batch,
        out_values,
        out_source,
        output=output,
        scalar=(has_pivot or spec_active) and output == "series",
        keep_errors=on_error == "keep",
    )
