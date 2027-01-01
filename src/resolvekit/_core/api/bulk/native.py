"""Native input capture and output assembly for bulk calls."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal

from resolvekit._core.model import EntityRecord
from resolvekit._core.util.dates import check_day_unit
from resolvekit._core.util.lookup_input import is_missing
from resolvekit._core.util.pandas_text import text_dtype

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

    with suppress(ImportError):
        import pyarrow as pa

        if isinstance(values, (pa.Array, pa.ChunkedArray)):
            _df_hint = "convert it first: values.to_pylist()"
        elif isinstance(values, (pa.Table, pa.RecordBatch)):
            _df_hint = "convert one column first: values['col_name'].to_pylist()"
    with suppress(ImportError):
        import pandas as pd

        if isinstance(
            values, (pd.Index, pd.api.extensions.ExtensionArray)
        ) and not isinstance(values, pd.MultiIndex):
            _df_hint = "convert it first: pd.Series(values)"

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


def check_same_index(column: Any, index: Any, name: str) -> None:
    """Refuse a pandas Series whose index differs from that of the values.

    Rows are paired by position, so such a Series would give a row the value of
    another one.

    Args:
        column: The Series, or anything else, which has no index to compare.
        index: The index of the values, or None if they have none.
        name: The argument that holds the column, for the message.

    Raises:
        ValueError: If the indexes differ.
    """
    if index is None:
        return
    import pandas as pd

    if (
        isinstance(column, pd.Series)
        and len(column) == len(index)
        and not column.index.equals(index)
    ):
        raise ValueError(
            f"{name} and the values are pandas Series with different indexes. "
            "Rows are paired by position. Give both the same index, or pass "
            f"{name} as an array with .to_numpy() if the positions already match"
        )


def _to_plain_list(v: Any) -> list[Any]:
    """Materialize a column (list, Series or ndarray) to a list.

    A missing value becomes None, and a NumPy datetime a ``date`` or ``datetime``
    object. A year, a month or a week raises ``ValueError``. Arrays may have several
    dimensions, so that each row can hold a list-valued hint.
    """
    return [
        None
        if is_missing(item)
        else _numpy_datetimes_to_python(item)
        if type(item).__module__ == "numpy" and type(item).__name__ == "datetime64"
        else item
        for item in _column_items(v)
    ]


def _column_items(v: Any) -> Iterable[Any]:
    """Return the items of a column, which stay as its library gives them."""
    if isinstance(v, list):
        return v
    try:
        import pandas as pd

        if isinstance(v, pd.Series):
            return v.tolist()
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
            # tolist() would turn nanoseconds into integers.
            return list(v) if v.dtype.kind == "m" else v.tolist()
    except ImportError:
        pass
    return v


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
        items = raw.astype(object).tolist()
        return _BulkInput(kind, items, index=raw.index, name=raw.name)
    if kind == "polars":
        return _BulkInput(kind, raw.to_list(), name=raw.name)
    if kind == "numpy":
        _validate_numpy_column(raw)
        # tolist() would turn nanoseconds into integers, which read as codes.
        items = list(raw) if raw.dtype.kind in "mM" else raw.tolist()
        return _BulkInput(kind, items)
    if kind == "dict":
        return _BulkInput(kind, list(raw.values()), keys=list(raw))
    return _BulkInput(kind, list(raw))


def _validate_numpy_column(values: Any) -> None:
    if values.ndim != 1:
        raise ValueError(
            f"expected a one-dimensional NumPy array; got shape {values.shape}"
        )


def _build_output(
    values: list[Any], batch: _BulkInput, *, text: bool, kept: bool
) -> Any:
    """Assemble the column of values that ``to=`` gives.

    Args:
        values: One value for each row.
        batch: The input.
        text: Whether the output is text for every entity.
        kept: Whether a row has its input as the value.
    """
    if batch.kind not in ("pandas", "polars"):
        return _build_native(values, batch)
    kinds = {*map(type, values)} - {type(None)}
    if batch.kind == "pandas":
        # A kept input can be anything.
        return _build_native(
            values, batch, item=str if text and kinds <= {str} else None
        )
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


def _build_typed(values: list[Any], batch: _BulkInput, item: type) -> Any:
    """Assemble a Series of *item* or missing values from a pandas or Polars input.

    In pandas, truth values have the dtype ``boolean``, so that a column with missing
    values can still filter a frame.
    """
    if batch.kind == "polars":
        import polars as pl

        dtype = {float: pl.Float64, bool: pl.Boolean}.get(item, pl.String)
        return pl.Series(name=batch.name or "", values=values, dtype=dtype)
    import pandas as pd

    dtype = {float: "float64", bool: "boolean"}.get(item) or text_dtype()
    return pd.Series(values, index=batch.index, name=batch.name, dtype=dtype)


def _build_native(
    values: list[Any], batch: _BulkInput, *, item: type[bool] | type[str] | None = None
) -> Any:
    """Assemble per-row values into the input container type.

    Args:
        values: One value for each row.
        batch: The input.
        item: Type of every value, for a column with that dtype. A text column can
            also hold None, so NumPy keeps it as objects. None makes a column of
            objects.
    """
    if batch.kind == "pandas":
        import pandas as pd

        dtype = text_dtype() if item is str else item or object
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
