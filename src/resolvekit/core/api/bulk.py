"""``_bulk_dispatch`` — batch resolution with native-shape dispatch.

Returns the user's native shape directly when ``to=`` is a scalar pivot or
a spec is active with ``output="series"``, or a
:class:`~resolvekit.core.model.bulk_result.BulkResult` otherwise.

The public surface lives at :func:`resolvekit.bulk` (convenience layer) and
:meth:`Resolver.bulk`; both delegate here.
"""

from __future__ import annotations

import difflib
import time
import warnings
import weakref
from collections.abc import Iterable
from typing import Any, Literal, cast

from resolvekit.core.api.code_lookup import code_collision_error
from resolvekit.core.api.context_input import (
    _prepare_context,
    _validate_context_keys,
    _with_resolved_country,
    coerce_context,
)
from resolvekit.core.api.loading import _resolution_error
from resolvekit.core.api.output_spec import UNSET as _UNSET
from resolvekit.core.api.output_spec import (
    OutputSpec,
    _coerce_on_missing,
    apply_output,
)
from resolvekit.core.errors import (
    AmbiguousResolutionError,
    CrosswalkError,
    ResolutionError,
    UnknownCodeSystemError,
)
from resolvekit.core.linking.exact_code import check_deadline
from resolvekit.core.model import (
    EntityRecord,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.model.bulk_result import BulkResult
from resolvekit.core.model.crosswalk import _MISSING, Crosswalk
from resolvekit.core.model.entity_attributes import (
    dispatch_pivot,
    validate_pivot_target,
)
from resolvekit.core.model.result import ReasonCode
from resolvekit.core.util.lookup_input import coerce_lookup_input


def _closest_match(value: str, choices: tuple[str, ...]) -> str | None:
    """Return the closest match to *value* from *choices*, or None."""
    matches = difflib.get_close_matches(value, choices, n=1, cutoff=0.6)
    return matches[0] if matches else None


_InputKind = Literal["pandas", "polars", "numpy", "list", "tuple", "dict"]


def _detect_input_kind(values: Any) -> tuple[_InputKind, Any]:
    """Classify *values* into a supported input kind.

    Returns a ``(kind, values)`` pair.  Raises ``TypeError`` for unsupported
    types (generators, arbitrary iterables, etc.).
    """
    # Check pandas first (before numpy — pd.Series IS array-like).
    try:
        import pandas as pd

        if isinstance(values, pd.Series):
            return "pandas", values
    except ImportError:
        pass

    try:
        import polars as pl

        if isinstance(values, pl.Series):
            return "polars", values
    except ImportError:
        pass

    try:
        import numpy as np

        if isinstance(values, np.ndarray):
            return "numpy", values
    except ImportError:
        pass

    if isinstance(values, list):
        return "list", values
    if isinstance(values, tuple):
        return "tuple", values
    if isinstance(values, dict):
        return "dict", values

    # Generators and other iterables: refuse with a hint.
    if hasattr(values, "__iter__") and not hasattr(values, "__len__"):
        err = TypeError(
            f"bulk() does not accept generators or arbitrary iterables "
            f"(got {type(values).__name__!r}); "
            f"materialize first: list(values)"
        )
        setattr(err, "hint", "materialize first: list(values)")  # noqa: B010
        raise err

    # Check if a DataFrame was passed — give a column-extraction hint.
    _df_hint: str | None = None
    try:
        import pandas as pd

        if isinstance(values, pd.DataFrame):
            _df_hint = "extract one column first: values['col_name']"
    except ImportError:
        pass
    if _df_hint is None:
        try:
            import polars as pl

            if isinstance(values, pl.DataFrame):
                _df_hint = (
                    "extract one column first: "
                    "values['col_name'] or values.get_column('col_name')"
                )
        except ImportError:
            pass

    _base_msg = (
        f"bulk() values must be a list, tuple, dict, numpy ndarray, "
        f"pd.Series, or pl.Series; got {type(values).__name__!r}"
    )
    raise TypeError(_base_msg + (f"; {_df_hint}" if _df_hint else ""))


def _is_per_row_value(v: Any) -> bool:
    """Return True when *v* is a Series, list, or numpy array (per-row context value)."""
    if isinstance(v, list):
        return True
    try:
        import pandas as pd

        if isinstance(v, pd.Series):
            return True
    except ImportError:
        pass
    try:
        import polars as pl

        if isinstance(v, (pl.Series, pl.Expr)):
            return True
    except ImportError:
        pass
    try:
        import numpy as np

        if isinstance(v, np.ndarray):
            return True
    except ImportError:
        pass
    return False


def _context_has_per_row_value(context: Any) -> bool:
    """Return True when *context* is a dict carrying any per-row (Series/list/array) value.

    Such a context bypasses eager coercion and the uniform-context dedup path,
    routing through the per-row ``_dedup_pairs`` machinery instead.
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


def _to_plain_list(v: Any) -> list[Any]:
    """Materialize a per-row context value (list, Series, or ndarray) to a list."""
    if isinstance(v, list):
        return v
    try:
        import pandas as pd

        if isinstance(v, pd.Series):
            return [
                None if missing else value
                for value, missing in zip(v.tolist(), v.isna().tolist(), strict=True)
            ]
    except ImportError:
        pass
    try:
        import polars as pl

        if isinstance(v, pl.Series):
            return v.to_list()
    except ImportError:
        pass
    try:
        import numpy as np

        if isinstance(v, np.ndarray):
            return v.tolist()
    except ImportError:
        pass
    return list(v)


def _context_columns(context: dict[str, Any], n: int) -> dict[str, list[Any]]:
    _validate_context_keys(context)
    return {
        key: _extract_scalar_list(value, n, key)
        if _is_per_row_value(value)
        else [value] * n
        for key, value in context.items()
    }


def _typed_key(value: Any) -> Any:
    """Fingerprint typed context input without conflating null and strings."""
    if isinstance(value, dict):
        data = frozenset((key, _typed_key(item)) for key, item in value.items())
    elif isinstance(value, (set, frozenset)):
        data = frozenset(_typed_key(item) for item in value)
    elif isinstance(value, (list, tuple)):
        data = tuple(_typed_key(item) for item in value)
    else:
        data = value
    return type(value), data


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
        if on_ambiguous == "raise" or (
            on_ambiguous == "best" and result._explicit_candidates
        ):
            if result._explicit_candidates:
                raise code_collision_error(result._explicit_candidates)
            raise AmbiguousResolutionError(candidates=result.candidates)
        if on_ambiguous == "best":
            # Return a synthetic RESOLVED result wrapping the top candidate.
            top = result.candidates[0] if result.candidates else None
            if top is not None:
                displayed = result.model_copy(
                    update={
                        "status": ResolutionStatus.RESOLVED,
                        "entity_id": top.entity_id,
                        "pack_id": top.pack_id or result.pack_id,
                    }
                )
                displayed._raw_decision = result
                return displayed
        return None  # on_ambiguous="null"

    # NO_MATCH or ERROR
    if not_found == "raise":
        raise ResolutionError(
            status=result.status,
            candidates=(),
            message=f"no match for {original!r}",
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


def _flatten_input(
    kind: _InputKind,
    raw: Any,
) -> tuple[list[Any], Any, Any, str | None, list[str] | None]:
    """Capture native shape metadata without interpreting individual rows."""
    if kind == "pandas":
        mask = raw.isna().tolist()
        items = [
            None if missing else value
            for value, missing in zip(raw.astype(object), mask, strict=True)
        ]
        return items, raw.index, raw.name, None, None
    if kind == "polars":
        return raw.to_list(), None, None, raw.name, None
    if kind == "numpy":
        return raw.tolist(), None, None, None, None
    if kind == "dict":
        return list(raw.values()), None, None, None, list(raw)
    return list(raw), None, None, None, None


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
) -> tuple[list[ResolutionResult], list[Any], list[int | None], ResolutionResult]:
    ref = weakref.ref(resolver)
    missing = ResolutionResult(
        status=ResolutionStatus.NO_MATCH, reasons=(ReasonCode.INVALID_QUERY,)
    )._bind_explanation(ref, source="missing_input")
    timeout = resolver._lookup_timeout(None)
    fixed_context, country_name = (
        _prepare_context(context) if columns is None else (None, None)
    )
    if country_name is not None and timeout is None:
        assert fixed_context is not None
        fixed_context = _with_resolved_country(fixed_context, country_name, resolver)
        country_name = None
    typed_contexts: dict[Any, tuple[Any, Any]] = {}
    reviewed = (
        _crosswalk_results(items, crosswalk, resolver) if crosswalk is not None else {}
    )
    seen: dict[str | tuple[str, Any], int] = {}
    results: list[ResolutionResult] = []
    originals: list[Any] = []
    indexer: list[int | None] = []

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
                raw_context = {
                    key: values[row_index] for key, values in columns.items()
                }
                signature = _typed_key(raw_context)
                if signature not in typed_contexts:
                    validated = coerce_context(
                        raw_context, resolver=resolver, deadline=deadline
                    )
                    check_deadline(deadline)
                    validated_key = (
                        validated._cache_key() if validated is not None else ()
                    )
                    typed_contexts[signature] = (validated, validated_key)
                row_context, context_key = typed_contexts[signature]
                key = (text, context_key)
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
                )
        except Exception as exc:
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
            unique_out.append(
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
    """
    if output not in {"series", "record", "frame"}:
        raise ValueError(
            f"output={output!r} is not valid; "
            "expected one of 'series', 'record', 'frame'"
        )
    if on_error not in {"raise", "null", "keep"}:
        _did_you_mean = _closest_match(on_error, ("raise", "null", "keep"))
        raise ValueError(
            f"on_error={on_error!r} is not valid; "
            f"expected one of 'raise', 'null', 'keep'"
            + (f"; did you mean {_did_you_mean!r}?" if _did_you_mean else "")
        )
    if on_ambiguous not in {"raise", "null", "best"}:
        _did_you_mean = _closest_match(on_ambiguous, ("raise", "null", "best"))
        raise ValueError(
            f"on_ambiguous={on_ambiguous!r} is not valid; "
            f"expected one of 'raise', 'null', 'best'"
            + (f"; did you mean {_did_you_mean!r}?" if _did_you_mean else "")
        )
    if on_missing not in {"raise", "null", "auto"}:
        _did_you_mean = _closest_match(on_missing, ("raise", "null", "auto"))
        raise ValueError(
            f"on_missing={on_missing!r} is not valid; "
            f"expected one of 'raise', 'null', 'auto'"
            + (f"; did you mean {_did_you_mean!r}?" if _did_you_mean else "")
        )

    kind, raw = _detect_input_kind(values)
    items, orig_index, orig_name, orig_polars_name, orig_keys = _flatten_input(
        kind, raw
    )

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
                on_missing=_coerce_on_missing(on_missing),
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
        columns = _context_columns(context, len(items))

    unique_results, originals, indexer, missing = _resolve_rows(
        resolver=resolver,
        items=items,
        domains=domains,
        from_system=from_system,
        context=context,
        columns=columns,
        include_entity=include_entity_for_call,
        on_error=on_error,
        crosswalk=crosswalk,
    )
    out_values, out_source = _assemble_output(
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

    scalar_to = (has_pivot or spec_active) and output == "series"

    if scalar_to:
        # Return the native shape directly — no BulkResult wrapper.
        return _build_native(
            out_values,
            kind,
            orig_index=orig_index,
            orig_name=orig_name,
            orig_polars_name=orig_polars_name,
            orig_keys=orig_keys,
        )

    object_values = (
        kind == "polars"
        and on_error == "keep"
        and any(
            result.status is ResolutionStatus.ERROR and not isinstance(value, str)
            for result, value in zip(out_source, out_values, strict=True)
        )
    )
    if output == "record":
        # Series-of-struct: each element is a dict of per-row diagnostics.
        records = [
            _record_from_result(r, v)
            for r, v in zip(out_source, out_values, strict=True)
        ]
        native = _build_records_native(
            records,
            kind,
            orig_index=orig_index,
            orig_name=orig_name,
            orig_polars_name=orig_polars_name,
            orig_keys=orig_keys,
            object_values=object_values,
        )
        return BulkResult(values=native, source=out_source, kind=kind)

    if output == "frame":
        # Flat DataFrame: one column per record field, built column-oriented.
        frame_cols = _frame_columns_from_output(out_source, out_values)
        native = _build_frame_native(
            frame_cols, kind, orig_index=orig_index, object_values=object_values
        )
        return BulkResult(values=native, source=out_source, kind=kind)

    # Default: wrap the native series of pivot/result values in BulkResult.
    native = _build_native(
        out_values,
        kind,
        orig_index=orig_index,
        orig_name=orig_name,
        orig_polars_name=orig_polars_name,
        orig_keys=orig_keys,
    )
    return BulkResult(
        values=native,
        source=out_source,
        kind=kind,
    )


def _record_from_result(result: ResolutionResult, pivot_value: Any) -> dict[str, Any]:
    """Build the per-row record dict used by output='record' / 'frame'.

    When no pivot is active, ``pivot_value`` is the raw ``ResolutionResult``
    object.  We extract ``entity_id`` as a primitive rather than embedding the
    model — polars cannot store nested pydantic objects in a Struct Series.
    """
    if result.status is not ResolutionStatus.ERROR and isinstance(
        pivot_value, ResolutionResult
    ):
        # No pivot was applied; use entity_id as the scalar "value".
        value: Any = pivot_value.entity_id
    else:
        value = pivot_value
    return {
        "value": value,
        "status": result.status.value,
        "entity_id": result.entity_id,
        "confidence": result.confidence,
        "pack_id": result.pack_id,
        "query_text": result.query_text,
    }


def _build_records_native(
    records: list[dict[str, Any]],
    kind: _InputKind,
    *,
    orig_index: Any,
    orig_name: Any,
    orig_polars_name: str | None,
    orig_keys: list[str] | None = None,
    object_values: bool = False,
) -> Any:
    """Series-of-dict assembly for ``output='record'``."""
    if kind == "pandas":
        import pandas as pd

        return pd.Series(records, index=orig_index, name=orig_name, dtype=object)
    if kind == "polars":
        import polars as pl

        # A Struct field cannot hold Object values, so retain the entire row.
        use_object = object_values or _polars_needs_object(
            row["value"] for row in records
        )
        dtype = pl.Object if use_object else None
        return pl.Series(name=orig_polars_name or "", values=records, dtype=dtype)
    if kind == "numpy":
        import numpy as np

        return np.array(records, dtype=object)
    if kind == "tuple":
        return tuple(records)
    if kind == "dict":
        # Project back to the same-keyed dict; orig_keys is always set for dict input.
        assert orig_keys is not None
        return dict(zip(orig_keys, records, strict=True))
    return records


def _frame_columns_from_output(
    out_source: list[ResolutionResult],
    out_values: list[Any],
) -> dict[str, list[Any]]:
    """Build column-oriented data for ``output='frame'`` without a N-dict intermediate."""
    col_value: list[Any] = []
    col_status: list[Any] = []
    col_entity_id: list[Any] = []
    col_confidence: list[Any] = []
    col_pack_id: list[Any] = []
    col_query_text: list[Any] = []
    for r, v in zip(out_source, out_values, strict=True):
        if r.status is not ResolutionStatus.ERROR and isinstance(v, ResolutionResult):
            col_value.append(v.entity_id)
        else:
            col_value.append(v)
        col_status.append(r.status.value)
        col_entity_id.append(r.entity_id)
        col_confidence.append(r.confidence)
        col_pack_id.append(r.pack_id)
        col_query_text.append(r.query_text)
    return {
        "value": col_value,
        "status": col_status,
        "entity_id": col_entity_id,
        "confidence": col_confidence,
        "pack_id": col_pack_id,
        "query_text": col_query_text,
    }


def _build_frame_native(
    columns: dict[str, list[Any]],
    kind: _InputKind,
    *,
    orig_index: Any,
    object_values: bool = False,
) -> Any:
    """DataFrame assembly for ``output='frame'``.

    Accepts column-oriented data (dict of column-name → value list) rather than
    a list-of-dicts, so no N-dict intermediate is ever allocated.

    For pandas/polars, returns a DataFrame.  For non-DataFrame inputs (list,
    tuple, numpy), falls back to a list-of-dicts to preserve existing behaviour.
    """
    if kind == "pandas":
        import pandas as pd

        return pd.DataFrame(columns, index=orig_index)
    if kind == "polars":
        import polars as pl

        if object_values or _polars_needs_object(columns["value"]):
            return pl.DataFrame(columns, schema_overrides={"value": pl.Object})
        return pl.DataFrame(columns)
    # Non-DataFrame kinds: reconstruct list-of-dicts for backward compatibility.
    col_names = list(columns)
    col_lists = [columns[k] for k in col_names]
    return [
        dict(zip(col_names, row, strict=True)) for row in zip(*col_lists, strict=True)
    ]


def _polars_needs_object(values: Iterable[object]) -> bool:
    """Detect values Polars would reject or coerce to a different Python type."""
    first_type = None
    for value in values:
        if value is None:
            continue
        if isinstance(value, EntityRecord):
            return True
        # Older Polars versions infer signed Int64 for Python integers.
        if isinstance(value, int) and not -(2**63) <= value < 2**63:
            return True
        value_type = type(value)
        if first_type is not None and value_type is not first_type:
            return True
        first_type = value_type
    return False


def _build_native(
    values: list[Any],
    kind: _InputKind,
    *,
    orig_index: Any,
    orig_name: Any,
    orig_polars_name: str | None,
    orig_keys: list[str] | None = None,
) -> Any:
    """Assemble the per-row *values* back into the user's native flavor."""
    if kind == "pandas":
        import pandas as pd

        return pd.Series(values, index=orig_index, name=orig_name, dtype=object)
    if kind == "polars":
        import polars as pl

        return pl.Series(name=orig_polars_name or "", values=values, dtype=pl.Object)
    if kind == "numpy":
        import numpy as np

        return np.array(values, dtype=object)
    if kind == "tuple":
        return tuple(values)
    if kind == "dict":
        # Project resolved values back to the same-keyed dict; orig_keys always set.
        assert orig_keys is not None
        return dict(zip(orig_keys, values, strict=True))
    return values  # list
