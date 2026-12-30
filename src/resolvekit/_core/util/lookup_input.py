"""Convert public lookup values and numeric catalogue codes to consistent text."""

from decimal import Decimal
from numbers import Real
from typing import SupportsInt, cast

type _LookupText = str | int | float | Real


def _numeric_to_str(value: Real | Decimal | int | float) -> str:
    """Canonicalize integral values without narrowing high-precision inputs."""
    try:
        integer = int(cast(SupportsInt, value))
        if value == integer:
            return str(integer)
    except (ValueError, OverflowError):
        # Infinity or an extended float beyond Python's integer digit limit.
        pass
    return str(value)


def is_missing(value: object) -> bool:
    """Return whether a cell is empty: None, NaN, NaT or ``pandas.NA``."""
    if value is None:
        return True
    cls = type(value)
    # Whole columns are checked, and the ABC check is slow, so builtins go first.
    if cls is str:
        return False
    if cls is float or cls is int or cls is bool or isinstance(value, Real):
        return bool(value != value)  # noqa: PLR0124 - NaN without narrowing
    if isinstance(value, Decimal):
        # A signalling NaN raises on comparison.
        return value.is_nan()
    if cls.__module__ == "numpy" and cls.__name__ == "datetime64":
        return bool(value != value)  # noqa: PLR0124 - NaT without importing numpy
    return cls.__module__.startswith("pandas.") and cls.__name__ in {
        "NAType",
        "NaTType",
    }


def coerce_lookup_input(value: object) -> str | None:
    """Return the text to look up, or None for a missing value.

    Raises:
        TypeError: If the value is neither text nor a number.
    """
    if isinstance(value, str):
        return value
    if is_missing(value):
        return None
    is_number = isinstance(value, (Real, Decimal)) and not isinstance(value, bool)
    # numpy counts a duration as an integer.
    if is_number and type(value).__name__ != "timedelta64":
        return _numeric_to_str(value)
    if isinstance(value, (list, tuple)) and value:
        err = TypeError(
            f"expected one str or number, got a {type(value).__name__}; "
            "rk.bulk(values=[...]) takes many values, each one a str or a number"
        )
        setattr(err, "hint", "rk.bulk(values=[...])")  # noqa: B010
        raise err
    raise TypeError(f"expected a str or a number; got {type(value).__name__!r}")
