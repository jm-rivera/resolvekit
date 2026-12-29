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


def coerce_lookup_input(value: object) -> str | None:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, Decimal):
        # ``is_nan`` covers signalling NaN, which raises on comparison.
        return None if value.is_nan() else _numeric_to_str(value)
    if isinstance(value, Real) and not isinstance(value, bool):
        return None if value != value else _numeric_to_str(value)  # noqa: PLR0124 - NaN without narrowing
    if isinstance(value, (list, tuple)) and value:
        err = TypeError(
            f"expected one str or number, got a {type(value).__name__}; "
            "rk.bulk(values=[...]) takes many values, each one a str or a number"
        )
        setattr(err, "hint", "rk.bulk(values=[...])")  # noqa: B010
        raise err
    raise TypeError(f"expected a str or a number; got {type(value).__name__!r}")
