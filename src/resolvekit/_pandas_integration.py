"""Pandas Series accessor registration — opt-in via ``import resolvekit.pandas``.

Importing ``resolvekit.pandas`` registers the ``resolvekit``
accessor on ``pd.Series``.

Call site::

    import resolvekit.pandas          # registers the accessor
    s.resolvekit.resolve(to="iso3")   # → pd.Series[str]
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from resolvekit.core.api.output_spec import UNSET

if TYPE_CHECKING:
    from resolvekit.core.api.query.match_policy import MinTier, TypePreference
    from resolvekit.core.model import ResolutionContext
    from resolvekit.core.model.crosswalk import Crosswalk

_REGISTERED: bool = False


def register() -> None:
    """Register the ``resolvekit`` pandas Series accessor (idempotent)."""
    global _REGISTERED
    if _REGISTERED:
        return

    try:
        import pandas as pd
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "The pandas integration requires pandas. "
            "Install it with: pip install 'resolvekit[pandas]'"
        ) from exc

    @pd.api.extensions.register_series_accessor("resolvekit")
    class _ResolveKitSeriesAccessor:
        """Pandas Series accessor for resolvekit operations.

        Registered under ``pd.Series.resolvekit``.  Activate by importing
        ``resolvekit.pandas`` once at the top of your module.

        Examples::

            import resolvekit.pandas
            df["iso3"] = df["country"].resolvekit.resolve(to="iso3")
            df["resolved"] = df["country"].resolvekit.bulk()
        """

        def __init__(self, series: pd.Series) -> None:
            self._series = series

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
        ) -> pd.Series:
            """Resolve the Series and pivot to a code or attribute.

            Shorthand for ``.bulk(to=to, ...)``.  Returns a ``pd.Series`` of
            pivoted values in the same index/name as the original.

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
                    Dict values may be a ``pd.Series`` for per-row context.
                from_system: Force code-system for lookup.
                not_found: ``"null"`` (default) or ``"raise"``.
                fill_value: String to write in rows without a match.
                on_error: ``"raise"`` (default), ``"null"``, or ``"keep"``.
                    Controls what happens when a per-row resolution raises an
                    unexpected error.  ``"raise"`` propagates the exception;
                    ``"null"`` silently returns ``None``; ``"keep"`` returns the
                    original input value.
                on_ambiguous: ``"null"`` (default), ``"raise"``, or ``"best"``.
                crosswalk: Reviewed mappings that bypass resolution. See
                    :func:`resolvekit.bulk`.
                min_tier: Weakest kind of match to accept: ``"exact"``,
                    ``"acronym"`` or ``"fts"``. See :func:`resolvekit.bulk`.
                prefer_types: Entity types that break a tie. See
                    :func:`resolvekit.bulk`.
                timeout: Time budget in seconds shared by all rows. See
                    :func:`resolvekit.bulk`.

            Returns:
                ``pd.Series`` of pivot values, aligned to the input Series.
            """
            return self.bulk(  # type: ignore[return-value]  # ty: ignore[invalid-return-type]
                to=to,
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

        def bulk(
            self,
            *,
            to: str | list[str] | None = None,
            output: str = "series",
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
        ) -> object:
            """Run bulk resolution on the Series.

            Delegates to :func:`resolvekit.bulk` with ``values=self._series``.

            Args:
                to: Optional pivot target, or a fallback list.
                output: ``"series"`` (default), ``"record"`` (Series-of-struct),
                    or ``"frame"`` (DataFrame).  Forwarded straight through to
                    the underlying dispatch.
                domain: Optional domain filter.
                context: Resolution hints, as a ``ResolutionContext`` or a plain ``dict``.
                    Dict shorthand keys: ``country`` (ISO alpha-2/alpha-3 or a country
                    name like ``"France"``), ``entity_types``, ``parent_ids``,
                    ``attributes`` (values that stored attributes must have) and
                    ``as_of``. An empty dict is treated as no context. Keys that
                    do not exist or that no searched domain can apply raise
                    ``UnknownContextKeyError``.
                    Dict values may be a ``pd.Series`` for per-row context.
                from_system: Force code-system for lookup.
                not_found: ``"null"`` (default) or ``"raise"``.
                fill_value: String to write in rows without a match.
                on_error: ``"raise"`` (default), ``"null"``, or ``"keep"``.
                    Controls what happens when a per-row resolution raises an
                    unexpected error.  ``"raise"`` propagates the exception;
                    ``"null"`` silently returns ``None``; ``"keep"`` returns the
                    original input value.
                on_ambiguous: ``"null"`` (default), ``"raise"``, or ``"best"``.
                crosswalk: Reviewed mappings that bypass resolution. See
                    :func:`resolvekit.bulk`.
                min_tier: Weakest kind of match to accept: ``"exact"``,
                    ``"acronym"`` or ``"fts"``. See :func:`resolvekit.bulk`.
                prefer_types: Entity types that break a tie. See
                    :func:`resolvekit.bulk`.
                timeout: Time budget in seconds shared by all rows. See
                    :func:`resolvekit.bulk`.

            Returns:
                Native ``pd.Series`` when ``to`` is a scalar, or
                :class:`~resolvekit.core.model.bulk_result.BulkResult`
                otherwise.
            """
            from resolvekit._convenience import _get_default

            return _get_default().bulk(
                values=self._series,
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

    _REGISTERED = True
