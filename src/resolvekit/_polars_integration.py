"""Registers the ``resolvekit`` namespaces of Polars expressions, Series and DataFrames."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from functools import wraps
from typing import TYPE_CHECKING, Any

from resolvekit._core.arguments import REMOVED_BULK_ARGUMENTS, refuse_arguments
from resolvekit._core.config import UNSET

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from resolvekit._core.api.policies import (
        OnAmbiguous,
        OnError,
        OnNoMatch,
        OnNoValue,
    )
    from resolvekit._core.api.query.match_policy import MinTier, TypePreference
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.errors import ResolverError
    from resolvekit._core.model import ResolutionContext

_lock = threading.Lock()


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
    from resolvekit._core.errors import ResolverError

    try:
        yield
    except ResolverError as error:
        raise _rebuildable(error) from error


def _require_output[**P, T](function: Callable[P, T]) -> Callable[P, T]:
    """Raise ``TypeError`` with what to write when the output is left out."""

    @wraps(function)
    def checked(*args: P.args, **kwargs: P.kwargs) -> T:
        if not args[1:] and "to" not in kwargs:  # Only self was given.
            raise TypeError(
                "an expression needs an output, as in "
                'pl.col("country").resolvekit.resolve("iso3"); for the result of each '
                'row, use rk.bulk(df["country"])'
            )
        return function(*args, **kwargs)

    return checked


def register() -> None:
    """Register the ``resolvekit`` Polars namespaces (idempotent)."""
    try:
        import polars as pl
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "The polars integration requires polars. "
            "Install it with: pip install 'resolvekit[polars]'"
        ) from exc

    from resolvekit._accessors import FrameAccessor, SeriesAccessor

    class _ResolveKitExprNamespace:
        """Polars Expr namespace for resolvekit operations.

        Registered under ``pl.Expr.resolvekit``.

        Examples::

            df.with_columns(iso3=pl.col("country").resolvekit.resolve("iso3"))
        """

        def __init__(self, expr: pl.Expr) -> None:
            self._expr = expr

        @refuse_arguments(**REMOVED_BULK_ARGUMENTS)
        @_require_output
        def resolve(
            self,
            to: str | list[str],
            *,
            resolver: Resolver | None = None,
            domain: str | list[str] | None = None,
            context: ResolutionContext | dict | None = None,
            from_system: str | None = None,
            on_no_match: OnNoMatch = "warn",
            on_ambiguous: OnAmbiguous = "warn",
            on_no_value: OnNoValue = "warn",
            on_error: OnError = "raise",
            fill_value: str | None = None,
            min_tier: MinTier | None = None,
            prefer_types: TypePreference = UNSET,
            timeout: float | None = None,
        ) -> pl.Expr:
            """Resolve column values and pivot to a code or attribute.

            Evaluates the expression in batches with ``map_batches``
            and returns an expression of the same shape.  For large batches, prefer
            ``rk.bulk(series, to=to)`` directly. The arguments are those of
            :meth:`Resolver.bulk`. Each batch issues its own warning, at the line that
            wrote the expression.

            Args:
                to: Output of each row (e.g. ``"iso3"``, ``"flag"``, ``"name"``), or a
                    fallback list such as ``["iso3", "name"]``.
                resolver: The resolver to use. ``None`` uses the one that is the
                    default when the expression is written.
                domain: Optional domain filter.
                context: Resolution hints. A ``pl.Expr`` or a materialized column
                    such as a ``pl.Series`` has one value for each row, and a list is
                    one value for every row. Expressions follow Polars
                    broadcasting rules. Materialized columns must have the same
                    length as the input batch. Use a column expression for grouped
                    or windowed resolution.
                    The expression captures the domain list, the entries of the
                    context, its attributes and its hints at construction. It copies
                    materialized columns. Mutable objects inside them remain shared.
                from_system: Force code-system for lookup.
                on_no_match: Policy for a row without a match.
                on_ambiguous: Policy for a row that could mean several entities.
                on_no_value: Policy for a match without the output.
                on_error: Policy for a row whose lookup failed. ``"keep"`` gives the
                    input as text.
                fill_value: Text for the rows without a value.
                min_tier: Weakest kind of match to accept.
                prefer_types: Entity types that break a tie.
                timeout: Time budget in seconds for each batch that Polars passes
                    in. That is the whole column, or one group in a grouped or
                    windowed expression. The clock starts when the batch runs.

            Returns:
                Polars ``Expr`` of pivot values.
            """
            from resolvekit._convenience import _get_default
            from resolvekit._core.api.bulk.native import (
                _is_per_row_value,
                _RowValues,
                _to_plain_list,
            )
            from resolvekit._core.api.bulk.rows import (
                NAMED_VALUES,
                check_bulk_context,
            )
            from resolvekit._core.api.output_spec import list_output_error
            from resolvekit._core.api.policies import check_row_policies
            from resolvekit._core.api.query.match_policy import (
                CallSite,
                match_policy_options,
                warnings_at,
            )
            from resolvekit._core.catalogue.options import check_timeout

            # Raise configuration errors directly, before Polars can wrap them.
            check_row_policies(
                on_no_match=on_no_match,
                on_ambiguous=on_ambiguous,
                on_no_value=on_no_value,
                on_error=on_error,
            )
            match_policy_options(min_tier, prefer_types)
            if timeout is not None:
                check_timeout(timeout)
            if isinstance(to, type):
                raise TypeError("to= must be a string or a list of strings here")
            if resolver is None:
                resolver = _get_default()
            if isinstance(to, list):
                to = list(to)
            resolver._output_target(to)
            if to == "aliases":
                raise list_output_error(to)
            domains = list(domain) if isinstance(domain, list) else domain
            searched = resolver._resolve_flow.check_options(domains, from_system)

            # Capture bindings now. Country lookups and row validation stay
            # inside bulk dispatch at collection time.
            source = self._expr
            site = CallSite.of_caller()
            fields: dict[tuple[str, ...], str] = {}
            expressions: list[pl.Expr] = []

            def capture(entries: dict[str, Any], *path: str) -> dict[str, Any]:
                """Copy the entries, and move the expressions to columns."""
                kept = {}
                for key, value in entries.items():
                    if isinstance(value, pl.Expr):
                        name = f"__resolvekit_ctx_{len(fields)}"
                        fields[*path, key] = name
                        expressions.append(value.alias(name))
                    elif _is_per_row_value(value):
                        # A one-row Series must stay a column. Polars would
                        # broadcast it if it were wrapped in a literal expression.
                        kept[key] = _RowValues(_to_plain_list(value))
                    elif not path and key in NAMED_VALUES and isinstance(value, dict):
                        kept[key] = capture(value, key)
                    else:
                        kept[key] = value
                return kept

            check_bulk_context(context, resolver=resolver, domains=searched)
            if isinstance(context, dict):
                context = capture(context)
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
                    batch_context = dict(context)
                    for outer in {path[0] for path in fields if len(path) > 1}:
                        batch_context[outer] = dict(batch_context[outer])
                    for (*path, key), name in fields.items():
                        entries = batch_context[path[0]] if path else batch_context
                        entries[key] = series.struct.field(name)

                with warnings_at(site), _errors_for_polars():
                    result = resolver.bulk(
                        values=values,
                        to=to,
                        domain=domains,
                        context=batch_context,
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
                # Attributes and kept inputs can have any type.
                result = [
                    None if value is None else str(value) for value in result.to_list()
                ]
                return pl.Series(values=result, dtype=pl.String)

            # Keep the whole input, including a multi-chunk column under
            # streaming collection, together for positional context columns.
            return source.map_batches(_apply, return_dtype=pl.String)

    class PolarsFrameAccessor(FrameAccessor):
        def _with_columns(self, columns: dict[str, Any]) -> pl.DataFrame:
            return self._frame.with_columns(
                [values.alias(name) for name, values in columns.items()]
            )

    with _lock:
        if "resolvekit" not in vars(pl.Series):
            pl.api.register_series_namespace("resolvekit")(SeriesAccessor)
        if "resolvekit" not in vars(pl.Expr):
            pl.api.register_expr_namespace("resolvekit")(_ResolveKitExprNamespace)
        if "resolvekit" not in vars(pl.DataFrame):
            pl.api.register_dataframe_namespace("resolvekit")(PolarsFrameAccessor)
