"""Native input capture and output assembly for bulk calls."""

from __future__ import annotations

import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from resolvekit.core.api.query.context import check_day_unit
from resolvekit.core.model import EntityRecord, ResolutionResult, ResolutionStatus
from resolvekit.core.model.bulk_result import BulkResult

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
    # Exact builtins cannot also be third-party containers. Keep subclasses
    # on the existing optional-type checks below.
    for builtin_type, builtin_kind in _BUILTIN_KINDS:
        if type(values) is builtin_type:
            return builtin_kind, values

    # Check pandas first (before numpy — pd.Series IS array-like).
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

    # Generators and other iterables: refuse with a hint.
    if hasattr(values, "__iter__") and not hasattr(values, "__len__"):
        err = TypeError(
            f"generators and arbitrary iterables are not accepted "
            f"(got {type(values).__name__!r}); "
            f"materialize first: list(values)"
        )
        setattr(err, "hint", "materialize first: list(values)")  # noqa: B010
        raise err

    # Check if a DataFrame was passed — give a column-extraction hint.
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


def _is_per_row_value(v: Any) -> bool:
    """Return True when *v* is a Series, list, or numpy array (per-row context value)."""
    if isinstance(v, list):
        return True
    # Exact scalar builtins cannot be a third-party per-row container.
    value_type = type(v)
    if (
        value_type is str
        or value_type is int
        or value_type is float
        or value_type is bool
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
    """Materialize a per-row context value (list, Series, or ndarray) to a list.

    NumPy datetimes become ``date`` or ``datetime`` objects. A year, a month or a week
    raises ``ValueError``. Arrays may have
    several dimensions, so that each row can hold a list-valued hint.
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


def _assemble_native(
    batch: _BulkInput,
    values: list[Any],
    source: list[ResolutionResult],
    *,
    output: str,
    scalar: bool,
    keep_errors: bool,
) -> Any:
    if scalar:
        return _build_native(values, batch)

    requires_object = (
        batch.kind == "polars"
        and keep_errors
        and any(
            result.status is ResolutionStatus.ERROR and not isinstance(value, str)
            for result, value in zip(source, values, strict=True)
        )
    )
    if output == "frame" and batch.kind in {"pandas", "polars"}:
        columns = _frame_columns_from_output(source, values)
        native = _build_frame_native(columns, batch, object_values=requires_object)
    elif output in {"record", "frame"}:
        # Non-dataframe inputs use the same rows for the frame fallback.
        records = [
            _record_fields(
                value,
                result.status.value,
                result.entity_id,
                result.confidence,
                result.pack_id,
                result.query_text,
            )
            for result, value in zip(source, values, strict=True)
        ]
        native = (
            records
            if output == "frame"
            else _build_records_native(records, batch, object_values=requires_object)
        )
    else:
        native = _build_native(values, batch)
    return BulkResult(values=native, source=source, kind=batch.kind)


def _record_fields(
    value: Any,
    status: Any,
    entity_id: Any,
    confidence: Any,
    pack_id: Any,
    query_text: Any,
) -> dict[str, Any]:
    """The field names and order shared by record and frame output."""
    return {
        "value": value,
        "status": status,
        "entity_id": entity_id,
        "confidence": confidence,
        "pack_id": pack_id,
        "query_text": query_text,
    }


def _build_records_native(
    records: list[dict[str, Any]],
    batch: _BulkInput,
    *,
    object_values: bool,
) -> Any:
    if batch.kind == "polars":
        import polars as pl

        # A Struct field cannot hold Object values, so retain the entire row.
        use_object = object_values or _polars_needs_object(
            row["value"] for row in records
        )
        dtype = pl.Object if use_object else None
        return pl.Series(name=batch.name or "", values=records, dtype=dtype)
    return _build_native(records, batch)


def _frame_columns_from_output(
    source: list[ResolutionResult],
    values: list[Any],
) -> dict[str, list[Any]]:
    """Build columns directly without allocating a row dict for each value."""
    col_value: list[Any] = []
    col_status: list[Any] = []
    col_entity_id: list[Any] = []
    col_confidence: list[Any] = []
    col_pack_id: list[Any] = []
    col_query_text: list[Any] = []
    for result, value in zip(source, values, strict=True):
        col_value.append(value)
        col_status.append(result.status.value)
        col_entity_id.append(result.entity_id)
        col_confidence.append(result.confidence)
        col_pack_id.append(result.pack_id)
        col_query_text.append(result.query_text)
    return _record_fields(
        col_value,
        col_status,
        col_entity_id,
        col_confidence,
        col_pack_id,
        col_query_text,
    )


def _build_frame_native(
    columns: dict[str, list[Any]],
    batch: _BulkInput,
    *,
    object_values: bool,
) -> Any:
    if batch.kind == "pandas":
        import pandas as pd

        value_column = _pandas_values(columns["value"], batch.index)
        frame = pd.DataFrame(columns | {"value": value_column}, index=batch.index)
        # Keep missing strings as None across pandas 2 and 3.
        for column, values in columns.items():
            if isinstance(frame[column].dtype, pd.StringDtype):
                frame[column] = pd.Series(values, index=frame.index, dtype=object)
        return frame

    import polars as pl

    if object_values or _polars_needs_object(columns["value"]):
        return pl.DataFrame(columns, schema_overrides={"value": pl.Object})
    return pl.DataFrame(columns)


def _pandas_values(values: list[Any], index: Any) -> Any:
    """Build a column with a numeric or boolean dtype only when it is lossless.

    A null becomes NaN, which turns whole numbers into floats. Integers that a
    float cannot hold exactly stay in an object column.
    """
    import pandas as pd

    inferred = pd.Series(values, index=index)
    if inferred.dtype.kind in "biuf" and all(
        old == new or pd.isna(new) for old, new in zip(values, inferred, strict=True)
    ):
        return inferred
    return pd.Series(values, index=index, dtype=object)


def _polars_needs_object(values: Iterable[object]) -> bool:
    """Detect values Polars would reject or coerce to a different Python type."""
    first_type = None
    for value in values:
        if value is None:
            continue
        if isinstance(value, EntityRecord):
            return True
        # Older Polars versions infer signed Int64 for Python integers.
        if isinstance(value, int) and not -(2**63) <= value < 2**63:
            return True
        value_type = type(value)
        if first_type is not None and value_type is not first_type:
            return True
        first_type = value_type
    return False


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
