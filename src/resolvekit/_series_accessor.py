"""The ``resolvekit`` accessor of a pandas or a Polars Series."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from resolvekit._core.arguments import REMOVED_BULK_ARGUMENTS, refuse_arguments
from resolvekit._core.config import UNSET

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl

    from resolvekit._core.api.policies import (
        OnAmbiguous,
        OnError,
        OnNoMatch,
        OnNoValue,
    )
    from resolvekit._core.api.query.match_policy import MinTier, TypePreference
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.model import EntityRecord, ResolutionContext


class SeriesAccessor:
    """Resolve the texts of a column with ``column.resolvekit``."""

    def __init__(self, column: pd.Series | pl.Series) -> None:
        self._column = column

    @refuse_arguments(**REMOVED_BULK_ARGUMENTS)
    def resolve(
        self,
        to: str | list[str] | type[EntityRecord] | None = None,
        *,
        resolver: Resolver | None = None,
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
        """Resolve each row, as :meth:`Resolver.bulk` does for the column.

        A row without a value gives ``None`` and is counted in one warning, where
        :func:`resolvekit.resolve` raises an error for an ambiguous text.

        Args:
            to: Output of each row, such as ``"iso3"``, ``"flag"`` or ``"name"``, or a
                fallback list such as ``["iso3", "name"]``. ``None`` gives the result
                of each row.
            resolver: The resolver to use. ``None`` uses the default one.
            domain: Optional domain filter.
            context: Resolution hints. A Series has one value for each row, and a
                list is one value for every row.
            from_system: Force code-system for lookup.
            on_no_match: Policy for a row without a match.
            on_ambiguous: Policy for a row that could mean several entities.
            on_no_value: Policy for a match without the output.
            on_error: Policy for a row whose lookup failed.
            fill_value: Text for the rows without a value.
            min_tier: Weakest kind of match to accept.
            prefer_types: Entity types that break a tie.
            timeout: Time budget in seconds shared by all rows.

        Returns:
            With ``to``, a Series of values with the name of the column, and its index
            in pandas. Without it, a :class:`~resolvekit.BulkResult`.
        """
        from resolvekit._convenience import _get_default

        return (_get_default() if resolver is None else resolver).bulk(
            self._column,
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

    if not TYPE_CHECKING:
        # Hidden from type checkers, which would accept every name because of it.
        def __getattr__(self, name: str) -> object:
            if name == "bulk":
                raise AttributeError(
                    "the bulk() method of the accessor is removed; use resolve(), "
                    "which takes the same arguments"
                )
            return object.__getattribute__(self, name)
