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
from typing import TYPE_CHECKING, Any

from resolvekit.core.api.output_spec import UNSET
from resolvekit.core.arguments import REMOVED_BULK_ARGUMENTS, refuse_arguments
from resolvekit.core.errors import ResolverError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from resolvekit.core.api.policies import (
        OnAmbiguous,
        OnError,
        OnNoMatch,
        OnNoValue,
    )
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

        @refuse_arguments(**REMOVED_BULK_ARGUMENTS)
        def resolve(
            self,
            *,
            to: str | list[str],
            domain: str | list[str] | None = None,
            context: ResolutionContext | dict | None = None,
            from_system: str | None = None,
            on_no_match: OnNoMatch = "warn",
            on_ambiguous: OnAmbiguous = "warn",
            on_no_value: OnNoValue = "warn",
            on_error: OnError = "raise",
            fill_value: str | None = None,
            crosswalk: Crosswalk | None = None,
            min_tier: MinTier | None = None,
            prefer_types: TypePreference = UNSET,
            timeout: float | None = None,
        ) -> pl.Expr:
            """Resolve column values and pivot to a code or attribute.

            Evaluates the expression via ``map_batches`` (batched, not per-element)
            and returns an expression of the same shape.  For large batches, prefer
            ``rk.bulk(values=series, to=to)`` directly. The arguments are those of
            :meth:`Resolver.bulk`. Each batch issues its own warning, at the line that
            wrote the expression.

            Args:
                to: Output of each row (e.g. ``"iso3"``, ``"flag"``, ``"name"``), or a
                    fallback list such as ``["iso3", "name"]``.
                domain: Optional domain filter.
                context: Resolution hints. A ``pl.Expr`` or a materialized column
                    such as a ``pl.Series`` has one value for each row, and a list is
                    one value for every row. Expressions follow Polars
                    broadcasting rules. Materialized columns must have the same
                    length as the input batch. Use a column expression for grouped
                    or windowed resolution.
                    The expression captures the domain list, the entries of the
                    context and its hints at construction. It copies materialized
                    columns. Mutable objects inside hints remain shared.
                from_system: Force code-system for lookup.
                on_no_match: Policy for a row without a match.
                on_ambiguous: Policy for a row that could mean several entities.
                on_no_value: Policy for a match without the output.
                on_error: Policy for a row whose lookup failed. ``"keep"`` gives the
                    input as text.
                fill_value: Text for the rows without a value.
                crosswalk: Reviewed mappings that bypass resolution. Not supported
                    together with per-row context.
                min_tier: Weakest kind of match to accept.
                prefer_types: Entity types that break a tie.
                timeout: Time budget in seconds for each batch that Polars passes
                    in. That is the whole column, or one group in a grouped or
                    windowed expression. The clock starts when the batch runs.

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
                _RowValues,
                _to_plain_list,
            )
            from resolvekit.core.api.bulk.rows import check_bulk_context
            from resolvekit.core.api.policies import check_row_policies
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
            check_row_policies(
                on_no_match=on_no_match,
                on_ambiguous=on_ambiguous,
                on_no_value=on_no_value,
                on_error=on_error,
            )
            match_policy_options(min_tier, prefer_types)
            if timeout is not None:
                check_timeout(timeout)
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
                    elif key == "hints" and isinstance(value, dict) and not path:
                        kept[key] = capture(value, key)
                    else:
                        kept[key] = value
                return kept

            check_bulk_context(
                context, resolver=resolver, domains=searched, crosswalk=crosswalk
            )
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
                    if "hints" in batch_context:
                        batch_context["hints"] = dict(batch_context["hints"])
                    for (*path, key), name in fields.items():
                        entries = batch_context["hints"] if path else batch_context
                        entries[key] = series.struct.field(name)

                with warnings_at(site), _errors_for_polars():
                    result = resolver.bulk(
                        values=values.to_list(),
                        to=to,
                        domain=domains,
                        context=batch_context,
                        from_system=from_system,
                        on_no_match=on_no_match,
                        on_ambiguous=on_ambiguous,
                        on_no_value=on_no_value,
                        on_error=on_error,
                        fill_value=fill_value,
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
