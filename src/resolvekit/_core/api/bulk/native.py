"""Native input capture and output assembly for bulk calls."""

from __future__ import annotations

import sys
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal

from resolvekit._core.api.query.context import check_day_unit
from resolvekit._core.model import EntityRecord

_InputKind = Literal["pandas", "polars", "numpy", "list", "tuple", "dict"]
_BUILTIN_KINDS: tuple[tuple[type, _InputKind], ...] = (
    (list, "list"),
    (tuple, "tuple"),
    (dict, "dict"),
)


def _detect_input_kind(values: Any) -> tuple[_InputKind, Any]:
    """Classify *values* into a supported input kind.

    Returns a ``(kind, values)`` pair.  Raises ``TypeError`` for unsupported
    types (generators, arbitrary iterables, etc.).
    """
    # Exact builtins cannot also be third-party containers. Subclasses go through
    # the optional-type checks below.
    for builtin_type, builtin_kind in _BUILTIN_KINDS:
        if type(values) is builtin_type:
            return builtin_kind, values

    # pandas comes before NumPy, because a Series is also array-like.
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

    for builtin_type, builtin_kind in _BUILTIN_KINDS:
        if isinstance(values, builtin_type):
            return builtin_kind, values

    if hasattr(values, "__iter__") and not hasattr(values, "__len__"):
        err = TypeError(
            f"generators and arbitrary iterables are not accepted "
            f"(got {type(values).__name__!r}); "
            f"materialize first: list(values)"
        )
        setattr(err, "hint", "materialize first: list(values)")  # noqa: B010
        raise err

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
        f"values must be a list, tuple, dict, numpy ndarray, "
        f"pd.Series, or pl.Series; got {type(values).__name__!r}"
    )
    raise TypeError(_base_msg + (f"; {_df_hint}" if _df_hint else ""))


class _RowValues(list):
    """A context column, already read, with one value for each row."""


def _is_per_row_value(v: Any) -> bool:
    """Return True when *v* is a Series, an array or an expression.

    A list is one value.
    """
    if isinstance(v, _RowValues):
        return True
    # An exact builtin cannot be a third-party column.
    value_type = type(v)
    if (
        value_type is str
        or value_type is int
        or value_type is float
        or value_type is bool
        or value_type is list
        or value_type is type(None)
    ):
        return False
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


def _to_plain_list(v: Any) -> list[Any]:
    """Materialize a column (list, Series or ndarray) to a list.

    NumPy datetimes become ``date`` or ``datetime`` objects. A year, a month or a week
    raises ``ValueError``. Arrays may have several dimensions, so that each row can
    hold a list-valued hint.
    """
    if isinstance(v, list):
        return _convert_numpy_datetimes(v)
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
        if isinstance(v, pl.Expr):
            raise TypeError("Polars context expressions require .resolvekit.resolve()")
    except ImportError:
        pass
    try:
        import numpy as np

        if isinstance(v, np.ndarray):
            if v.ndim == 0:
                raise ValueError("expected a per-row NumPy array; got a 0-d array")
            if v.dtype.kind == "M":
                return _numpy_datetimes_to_python(v)
            return _convert_numpy_datetimes(v.tolist())
    except ImportError:
        pass
    return list(v)


def _convert_numpy_datetimes(values: list[Any]) -> list[Any]:
    """Return *values* with any ``np.datetime64`` items as Python objects."""
    np = sys.modules.get("numpy")
    if np is None or not any(isinstance(item, np.datetime64) for item in values):
        return values
    return [
        _numpy_datetimes_to_python(item) if isinstance(item, np.datetime64) else item
        for item in values
    ]


def _numpy_datetimes_to_python(value: Any) -> Any:
    """Convert a ``datetime64`` scalar or array with ``tolist()``.

    Raises:
        ValueError: If a value is a year, a month or a week.
    """
    import numpy as np

    check_day_unit(value)
    # Units finer than microseconds would otherwise come back as integers.
    if np.datetime_data(value.dtype)[0] in {"ns", "ps", "fs", "as"}:
        value = value.astype("datetime64[us]")
    return value.tolist()


@dataclass(frozen=True, slots=True)
class _BulkInput:
    """Materialized rows and the metadata needed to restore their shape."""

    kind: _InputKind
    items: list[Any]
    index: Any = None
    name: Any = None
    keys: list[str] | None = None


def _capture_input(values: Any) -> _BulkInput:
    kind, raw = _detect_input_kind(values)
    if kind == "pandas":
        mask = raw.isna().tolist()
        items = [
            None if missing else value
            for value, missing in zip(raw.astype(object), mask, strict=True)
        ]
        return _BulkInput(kind, items, index=raw.index, name=raw.name)
    if kind == "polars":
        return _BulkInput(kind, raw.to_list(), name=raw.name)
    if kind == "numpy":
        _validate_numpy_column(raw)
        return _BulkInput(kind, raw.tolist())
    if kind == "dict":
        return _BulkInput(kind, list(raw.values()), keys=list(raw))
    return _BulkInput(kind, list(raw))


def _validate_numpy_column(values: Any) -> None:
    if values.ndim != 1:
        raise ValueError(
            f"expected a one-dimensional NumPy array; got shape {values.shape}"
        )


def _build_output(values: list[Any], batch: _BulkInput, *, kept: bool) -> Any:
    """Assemble the column of values that ``to=`` gives.

    Args:
        values: One value for each row.
        batch: The input.
        kept: Whether a row has its input as the value.
    """
    if batch.kind != "polars":
        return _build_native(values, batch)
    kinds = {*map(type, values)} - {type(None)}
    if kinds <= {str}:
        return _build_native(values, batch, item=str)
    if not kept and len(kinds) == 1 and kinds != {EntityRecord}:
        import polars as pl

        with suppress(TypeError, OverflowError, pl.exceptions.PolarsError):
            typed = pl.Series(batch.name or "", values)
            # Polars can round a number, or add keys to a dict.
            if typed.dtype != pl.Object and typed.to_list() == values:
                return typed
    return _build_native(values, batch)


def _build_native(
    values: list[Any], batch: _BulkInput, *, item: type[bool] | type[str] | None = None
) -> Any:
    """Assemble per-row values into the input container type.

    Args:
        values: One value for each row.
        batch: The input.
        item: Type of every value, for a column with that dtype. A text column can
            also hold None, so pandas and NumPy keep it as objects. None makes a
            column of objects.
    """
    if batch.kind == "pandas":
        import pandas as pd

        dtype = bool if item is bool else object
        return pd.Series(values, index=batch.index, name=batch.name, dtype=dtype)
    if batch.kind == "polars":
        import polars as pl

        typed = pl.Boolean if item is bool else pl.String
        dtype = pl.Object if item is None else typed
        return pl.Series(name=batch.name or "", values=values, dtype=dtype)
    if batch.kind == "numpy":
        import numpy as np

        result = np.empty(len(values), dtype=bool if item is bool else object)
        result[:] = values
        return result
    if batch.kind == "tuple":
        return tuple(values)
    if batch.kind == "dict":
        assert batch.keys is not None
        return dict(zip(batch.keys, values, strict=True))
    return values
