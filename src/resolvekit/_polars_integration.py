"""Polars Expr namespace registration — opt-in via ``import resolvekit.polars``.

Call :func:`register` once (idempotent) to attach the ``resolvekit``
expression namespace to Polars.

Call site::

    import resolvekit.polars                           # registers the namespace
    df.with_columns(
        pl.col("country").resolvekit.resolve(to="iso3")
    )
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Literal

from resolvekit.core.api.output_spec import UNSET
from resolvekit.core.errors import ResolverError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from resolvekit.core.api.query.match_policy import MinTier, TypePreference
    from resolvekit.core.model import ResolutionContext
    from resolvekit.core.model.crosswalk import Crosswalk

_REGISTERED: bool = False


def _rebuildable(error: ResolverError) -> ResolverError:
    """Return a copy of *error* that Polars can recreate from a message.

    Polars adds the expression to the message and calls the class of the error with
    it. The arguments of several classes are not a message.
    """
    original = type(error)

    def initialize(self: ResolverError, message: str) -> None:
        Exception.__init__(self, message)
        self.__dict__.update(vars(error))

    def reduce(self: ResolverError) -> tuple[object, ...]:
        restore, (_, args), *state = original.__reduce__(self)
        return (restore, (original, args), *state)

    copy = type(
        original.__name__,
        (original,),
        {
            "__init__": initialize,
            "__reduce__": reduce,
            "__module__": original.__module__,
        },
    )
    return copy(str(error))


@contextmanager
def _errors_for_polars() -> Iterator[None]:
    try:
        yield
    except ResolverError as error:
        raise _rebuildable(error) from error


def register() -> None:
    """Register the ``resolvekit`` polars Expr namespace (idempotent)."""
    global _REGISTERED
    if _REGISTERED:
        return

    try:
        import polars as pl
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "The polars integration requires polars. "
            "Install it with: pip install 'resolvekit[polars]'"
        ) from exc

    @pl.api.register_expr_namespace("resolvekit")
    class _ResolveKitExprNamespace:
        """Polars Expr namespace for resolvekit operations.

        Registered under ``pl.Expr.resolvekit``.  Activate by importing
        ``resolvekit.polars`` once at the top of your module.

        Examples::

            import resolvekit.polars
            df.with_columns(
                pl.col("country").resolvekit.resolve(to="iso3").alias("iso3")
            )
        """

        def __init__(self, expr: pl.Expr) -> None:
            self._expr = expr

        def resolve(
            self,
            *,
            to: str | list[str],
            domain: str | list[str] | None = None,
            context: ResolutionContext | dict | None = None,
            from_system: str | None = None,
            not_found: Literal["null", "raise"] = "null",
            fill_value: str | None = None,
            on_error: str = "raise",
            on_ambiguous: str = "null",
            crosswalk: Crosswalk | None = None,
            min_tier: MinTier | None = None,
            prefer_types: TypePreference = UNSET,
            timeout: float | None = None,
        ) -> pl.Expr:
            """Resolve column values and pivot to a code or attribute.

            Evaluates the expression via ``map_batches`` (batched, not per-element)
            and returns an expression of the same shape.  For large batches, prefer
            ``rk.bulk(values=series, to=to)`` directly.

            Args:
                to: Target pivot (e.g. ``"iso3"``, ``"flag"``, ``"name"``), or a
                    fallback list such as ``["iso3", "name"]``.
                domain: Optional domain filter.
                context: Resolution hints, as a ``ResolutionContext`` or a plain ``dict``.
                    Dict shorthand keys: ``country`` (ISO alpha-2/alpha-3 or a country
                    name like ``"France"``), ``entity_types``, ``parent_ids``,
                    ``attributes`` (values that stored attributes must have) and
                    ``as_of``. An empty dict is treated as no context. Keys that
                    do not exist or that no searched domain can apply raise
                    ``UnknownContextKeyError``.
                    Dict values may be a ``pl.Expr`` or a materialized column such as
                    a ``pl.Series`` for per-row context. Expressions follow Polars
                    broadcasting rules. Materialized columns must have the same
                    length as the input batch. Use a column expression for grouped
                    or windowed resolution.
                    The expression captures the domain list and top-level context
                    entries at construction. It copies materialized columns. Mutable
                    objects inside hints remain shared.
                from_system: Force code-system for lookup.
                not_found: ``"null"`` (default) or ``"raise"``.
                fill_value: String to write in rows without a match.
                on_error: ``"raise"`` (default), ``"null"``, or ``"keep"``.
                    Controls what happens when a per-row resolution raises an
                    unexpected error.  ``"raise"`` propagates the exception;
                    ``"null"`` silently returns ``None``; ``"keep"`` returns the
                    original input string.
                on_ambiguous: ``"null"`` (default), ``"raise"``, or ``"best"``.
                crosswalk: Reviewed mappings that bypass resolution. Not supported
                    together with per-row context. See :func:`resolvekit.bulk`.
                min_tier: Weakest kind of match to accept: ``"exact"``,
                    ``"acronym"`` or ``"fts"``. See :func:`resolvekit.bulk`.
                prefer_types: Entity types that break a tie. See
                    :func:`resolvekit.bulk`.
                timeout: Time budget in seconds for each batch that Polars passes
                    in. That is the whole column, or one group in a grouped or
                    windowed expression. The clock starts when the batch runs.
                    See :func:`resolvekit.bulk`.

            Returns:
                Polars ``Expr`` of pivot values.
            """
            from resolvekit._convenience import _get_default
            from resolvekit.core.api._pivot import (
                _NON_SCALAR_PIVOTS,
                validate_scalar_pivot,
            )
            from resolvekit.core.api.bulk.native import (
                _is_per_row_value,
                _to_plain_list,
            )
            from resolvekit.core.api.bulk.rows import (
                _check_crosswalk_context,
                _context_has_per_row_value,
                _validate_row_policies,
            )
            from resolvekit.core.api.query.context import (
                check_context_keys,
            )
            from resolvekit.core.api.query.match_policy import (
                CallSite,
                match_policy_options,
                warnings_at,
            )
            from resolvekit.core.catalogue.options import check_timeout
            from resolvekit.core.errors import (
                UnknownCodeSystemError,
                UnknownOutputError,
            )
            from resolvekit.core.model.entity_attributes import (
                is_fixed_output,
                validate_pivot_target,
            )

            # Raise configuration errors directly, before Polars can wrap them.
            _validate_row_policies(
                on_error=on_error,
                on_ambiguous=on_ambiguous,
                not_found=not_found,
                fill_value=fill_value,
            )
            match_policy_options(min_tier, prefer_types)
            if timeout is not None:
                check_timeout(timeout)
            if _context_has_per_row_value(context):
                _check_crosswalk_context(crosswalk)
            resolver = _get_default()
            if isinstance(to, list):
                to = list(to)
                resolver._compile_output(to, "auto")
            else:
                validate_pivot_target(to)
                if to in _NON_SCALAR_PIVOTS:
                    validate_scalar_pivot(
                        to, available_code_systems=resolver.code_systems()
                    )
                try:
                    resolver._compile_output(to, "auto")
                except UnknownOutputError as exc:
                    if is_fixed_output(to):  # a malformed name token
                        raise
                    # bulk() raises this type for one unknown name.
                    raise UnknownCodeSystemError(to, exc.available) from None
            domains = list(domain) if isinstance(domain, list) else domain
            searched = resolver._validate_lookup_options(domains, from_system)

            # Capture bindings now. Country lookups and row validation stay
            # inside bulk dispatch at collection time.
            source = self._expr
            site = CallSite.of_caller()
            fields: dict[str, str] = {}
            bindings: dict[str, Any] = {}
            check_context_keys(
                context,
                resolver=resolver,
                domains=searched,
                columns=[
                    key
                    for key, value in context.items()
                    if isinstance(value, pl.Expr) or _is_per_row_value(value)
                ]
                if isinstance(context, dict)
                else (),
            )
            if isinstance(context, dict):
                expressions: list[pl.Expr] = []
                for key, value in context.items():
                    if isinstance(value, pl.Expr):
                        field_name = f"__resolvekit_ctx_{key}"
                        fields[key] = field_name
                        expressions.append(value.alias(field_name))
                    elif _is_per_row_value(value):
                        # A one-row Series must stay a column. Polars would
                        # broadcast it if it were wrapped in a literal expression.
                        bindings[key] = list(_to_plain_list(value))
                    else:
                        bindings[key] = value
                context = bindings
                if expressions:
                    # The struct takes the input's output name, renames
                    # included, even when only the schema determines it.
                    source = pl.struct([source, *expressions])

            def _apply(series: pl.Series) -> pl.Series:
                values = series
                batch_context = context
                if fields:
                    names = series.struct.fields
                    if len(names) != len(fields) + 1:
                        raise ValueError(
                            "expression context requires a single input column"
                        )
                    values = series.struct.field(names[0])
                    batch_context = bindings | {
                        key: series.struct.field(name) for key, name in fields.items()
                    }

                with warnings_at(site), _errors_for_polars():
                    result = resolver.bulk(
                        values=values.to_list(),
                        to=to,
                        output="series",
                        domain=domains,
                        context=batch_context,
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
                # Attributes and kept inputs can have any type.
                result = [None if value is None else str(value) for value in result]
                return pl.Series(values=result, dtype=pl.String)

            # Keep the whole input, including a multi-chunk column under
            # streaming collection, together for positional context columns.
            return source.map_batches(_apply, return_dtype=pl.String)

    _REGISTERED = True
