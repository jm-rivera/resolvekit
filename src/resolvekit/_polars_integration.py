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

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from resolvekit.core.model import ResolutionContext

_REGISTERED: bool = False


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
            to: str,
            domain: str | list[str] | None = None,
            context: ResolutionContext | dict | None = None,
            from_system: str | None = None,
            not_found: str = "null",
            on_error: str = "raise",
            on_ambiguous: str = "null",
        ) -> pl.Expr:
            """Resolve column values and pivot to a code or attribute.

            Evaluates the expression via ``map_batches`` (batched, not per-element)
            and returns an expression of the same shape.  For large batches, prefer
            ``rk.bulk(values=series, to=to)`` directly.

            Args:
                to: Target pivot (e.g. ``"iso3"``, ``"flag"``, ``"name"``).
                domain: Optional domain filter.
                context: Resolution hints, as a ``ResolutionContext`` or a plain ``dict``.
                    Dict shorthand keys: ``country`` (ISO alpha-2/alpha-3 or a country
                    name like ``"France"``), ``entity_types``, ``parent_ids``,
                    ``languages``, ``attributes`` (pack-specific escape hatch), and
                    ``as_of``. An empty dict is treated as no context. Unknown keys raise
                    ``UnknownContextKeyError`` listing the valid keys.
                    Dict values may be a ``pl.Expr`` or ``pl.Series`` for per-row context.
                    The expression captures the domain list and top-level context
                    entries at construction. Per-row lists become literals. Mutable
                    objects inside scalar hints remain shared.
                from_system: Force code-system for lookup.
                not_found: ``"null"`` (default), ``"raise"``, or sentinel.
                on_error: ``"raise"`` (default), ``"null"``, or ``"keep"``.
                    Controls what happens when a per-row resolution raises an
                    unexpected error.  ``"raise"`` propagates the exception;
                    ``"null"`` silently returns ``None``; ``"keep"`` returns the
                    original input string.
                on_ambiguous: ``"null"`` (default), ``"raise"``, or ``"best"``.

            Returns:
                Polars ``Expr`` of pivot values.
            """
            from resolvekit._convenience import _get_default
            from resolvekit.core.api._pivot import validate_scalar_pivot
            from resolvekit.core.api.bulk import _bulk_dispatch
            from resolvekit.core.api.bulk.native import _is_per_row_value
            from resolvekit.core.api.bulk.rows import _validate_row_policies
            from resolvekit.core.api.query.context import _validate_context_keys
            from resolvekit.core.api.query.operation import Operation

            # Raise configuration errors directly, before Polars can wrap them.
            _validate_row_policies(on_error=on_error, on_ambiguous=on_ambiguous)
            resolver = _get_default()
            validate_scalar_pivot(to, available_code_systems=resolver.code_systems())
            domains = list(domain) if isinstance(domain, list) else domain
            resolver._validate_lookup_options(domains, from_system)

            # Capture bindings now. Country lookups and row validation stay
            # inside bulk dispatch at collection time.
            fields: dict[str, pl.Expr] = {}
            scalars: dict[str, Any] = {}
            if isinstance(context, dict):
                _validate_context_keys(context)
                for key, value in context.items():
                    if isinstance(value, pl.Expr):
                        expr = value
                    elif isinstance(value, pl.Series):
                        expr = pl.lit(value)
                    elif _is_per_row_value(value):
                        expr = pl.lit(pl.Series(values=list(value)))
                    else:
                        scalars[key] = value
                        continue
                    fields[key] = expr.alias(f"__ctx_{key}")
                context = scalars

            source = self._expr
            if fields:
                source = pl.struct([self._expr.alias("__value__"), *fields.values()])

            field_names = tuple(fields)

            def _apply(series: pl.Series) -> pl.Series:
                values: pl.Series | list[Any] = series
                batch_context = context
                if field_names:
                    columns = series.to_frame("__s").unnest("__s")
                    values = columns["__value__"].to_list()
                    batch_context = scalars.copy()
                    for key in field_names:
                        batch_context[key] = columns[f"__ctx_{key}"].to_list()

                with Operation(resolver):
                    result = _bulk_dispatch(
                        resolver=resolver,
                        values=values,
                        to=to,
                        output="series",
                        domain=domains,
                        context=batch_context,
                        from_system=from_system,
                        not_found=not_found,
                        on_error=on_error,
                        on_ambiguous=on_ambiguous,
                    )
                vals = (
                    result.to_list() if isinstance(result, pl.Series) else list(result)
                )
                if on_error == "keep":
                    vals = [None if value is None else str(value) for value in vals]
                return pl.Series(values=vals, dtype=pl.String)

            return source.map_batches(_apply, return_dtype=pl.String)

    _REGISTERED = True
