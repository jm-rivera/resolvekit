"""The ``resolvekit`` accessors that pandas and Polars share."""

from __future__ import annotations

from collections.abc import Mapping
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

        A row without a value gives a missing value and is counted in one warning,
        where :func:`resolvekit.resolve` raises an error for an ambiguous text. The
        missing value is ``None`` in Polars. A pandas column of text has NaN, or
        ``pandas.NA`` before pandas 3.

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
        from resolvekit._convenience import _ActiveResolver

        with _ActiveResolver(resolver) as used:
            return used.bulk(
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


class FrameAccessor:
    """Add columns to a DataFrame with ``frame.resolvekit``."""

    def __init__(self, frame: pd.DataFrame | pl.DataFrame) -> None:
        self._frame = frame

    def _with_columns(self, columns: dict[str, Any]) -> pd.DataFrame | pl.DataFrame:
        """Return the frame with *columns* added, or in place of those of that name."""
        raise NotImplementedError

    def _label(self, name: Any) -> Any:
        """Return the label that a new column called *name* has in the frame.

        Raises:
            ValueError: If *name* stands for a group of columns.
        """
        return name

    @refuse_arguments(**REMOVED_BULK_ARGUMENTS)
    def add_columns(
        self,
        column: str,
        to: str | Mapping[str, str | list[str]],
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
        """Resolve a column once, and return the frame with the outputs added.

        The frame itself does not change. The rows follow the policies of
        :meth:`Resolver.bulk`, and the rows without a match are counted in one
        warning, whatever the number of outputs.

        Args:
            column: Name of the column to resolve.
            to: An output such as ``"iso3"``, which also names the new column. For
                several outputs, or other names, a mapping from the new columns to
                their outputs, such as ``{"code": "iso3", "country": "name"}``. A
                column in the mapping replaces one with the same name. ``"entity_id"``,
                ``"status"``, ``"score"``, ``"match_tier"`` and
                ``"is_spelling_correction"`` describe the match, unless the loaded
                data has a code or attribute of that name. ``"status"`` has a value in
                every row, and the others are missing in a row without an entity.
                A code found with ``from_system`` has no ``"score"``, unless
                ``Corrections`` or a capability with ``overrides_stored`` gave the
                answer. They cannot be part of a fallback list.
            resolver: The resolver to use. ``None`` uses the default one.
            domain: Optional domain filter.
            context: Resolution hints. A column of the frame, such as
                ``df["country"]``, has one value for each row, and a list is one
                value for every row.
            from_system: Force code-system for lookup.
            on_no_match: Policy for a row without a match.
            on_ambiguous: Policy for a row that could mean several entities.
            on_no_value: Policy for a match without the output.
            on_error: Policy for a row whose lookup failed.
            fill_value: Text for the rows without a value. The outputs that describe
                the match are not filled.
            min_tier: Weakest kind of match to accept.
            prefer_types: Entity types that break a tie.
            timeout: Time budget in seconds shared by all rows.

        Returns:
            A frame of the same library.

        Raises:
            ValueError: If the frame has a column with the name of the output, a new
                name stands for a group of columns in a pandas ``MultiIndex``, several
                columns have the name *column*, or the mapping is empty.
            TypeError: If *column* is not the name of one column, or *to* is a list.
        """
        from resolvekit._convenience import _ActiveResolver
        from resolvekit._core.api.bulk import SeveralOutputs

        source = self._frame[column]
        if len(source.shape) > 1:
            # A list, an array or a mask also selects several columns or rows.
            is_name = isinstance(column, str | int | tuple)
            count = list(self._frame.columns).count(column) if is_name else 0
            if count > 1:
                raise ValueError(
                    f"{count} columns have the name {column!r}; give the one to resolve "
                    "a name of its own"
                )
            raise TypeError(f"column= must be the name of one column, got {column!r}")
        if isinstance(to, str):
            if self._label(to) in self._frame.columns:
                raise ValueError(
                    f"the frame already has a column {to!r}; name the new column, as "
                    f"in to={{'resolved_{to}': {to!r}}}, or replace the old one with "
                    f"to={{{to!r}: {to!r}}}"
                )
            to = {to: to}
        elif not isinstance(to, Mapping):
            raise TypeError(
                f"to= must be an output or a mapping, got {type(to).__name__}; for "
                "two columns write to={'iso3': 'iso3', 'name': 'name'}, and for one "
                "column with a fallback to={'code': ['iso3', 'name']}"
            )
        if not to:
            raise ValueError("to= names no column")
        labels = [self._label(name) for name in to]
        with _ActiveResolver(resolver) as used:
            values = used.bulk(
                source,
                to=SeveralOutputs(tuple(to.values())),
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
        return self._with_columns(dict(zip(labels, values, strict=True)))

    if not TYPE_CHECKING:
        # Hidden from type checkers, which would accept every name because of it.
        def __getattr__(self, name: str) -> object:
            if name in ("resolve", "bulk"):
                raise AttributeError(
                    f"a DataFrame has no .resolvekit.{name}(); use "
                    'df.resolvekit.add_columns("country", "iso3"), or '
                    'df["country"].resolvekit.resolve("iso3") for one column'
                )
            return object.__getattribute__(self, name)
