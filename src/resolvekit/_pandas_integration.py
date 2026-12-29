"""Pandas Series accessor registration — opt-in via ``import resolvekit.pandas``.

Importing ``resolvekit.pandas`` registers the ``resolvekit``
accessor on ``pd.Series``.

Call site::

    import resolvekit.pandas          # registers the accessor
    s.resolvekit.resolve(to="iso3")   # → pd.Series[str]
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit.core.api.output_spec import UNSET
from resolvekit.core.arguments import REMOVED_BULK_ARGUMENTS, refuse_arguments

if TYPE_CHECKING:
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
        ) -> pd.Series:
            """Return an output of each row, as ``.bulk(to=to)`` does.

            The arguments are those of :meth:`Resolver.bulk`.

            Args:
                to: Output of each row (e.g. ``"iso3"``, ``"flag"``, ``"name"``), or a
                    fallback list such as ``["iso3", "name"]``.
                domain: Optional domain filter.
                context: Resolution hints. A Series has one value for each row, and a
                    list is one value for every row.
                from_system: Force code-system for lookup.
                on_no_match: Policy for a row without a match.
                on_ambiguous: Policy for a row that could mean several entities.
                on_no_value: Policy for a match without the output.
                on_error: Policy for a row whose lookup failed.
                fill_value: Text for the rows without a value.
                crosswalk: Reviewed mappings that bypass resolution.
                min_tier: Weakest kind of match to accept.
                prefer_types: Entity types that break a tie.
                timeout: Time budget in seconds shared by all rows.

            Returns:
                ``pd.Series`` of values with the index and name of the input.
            """
            return self.bulk(  # type: ignore[return-value]  # ty: ignore[invalid-return-type]
                to=to,
                domain=domain,
                context=context,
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

        @refuse_arguments(**REMOVED_BULK_ARGUMENTS)
        def bulk(
            self,
            *,
            to: str | list[str] | None = None,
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
        ) -> object:
            """Resolve the Series with the active resolver.

            The arguments are those of :meth:`Resolver.bulk`.

            Args:
                to: Output of each row, or a fallback list of names.
                domain: Optional domain filter.
                context: Resolution hints. A Series has one value for each row, and a
                    list is one value for every row.
                from_system: Force code-system for lookup.
                on_no_match: Policy for a row without a match.
                on_ambiguous: Policy for a row that could mean several entities.
                on_no_value: Policy for a match without the output.
                on_error: Policy for a row whose lookup failed.
                fill_value: Text for the rows without a value.
                crosswalk: Reviewed mappings that bypass resolution.
                min_tier: Weakest kind of match to accept.
                prefer_types: Entity types that break a tie.
                timeout: Time budget in seconds shared by all rows.

            Returns:
                :class:`~resolvekit.BulkResult`, or with ``to`` a ``pd.Series`` of
                values.
            """
            from resolvekit._convenience import _get_default

            return _get_default().bulk(
                values=self._series,
                to=to,
                domain=domain,
                context=context,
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

    _REGISTERED = True
