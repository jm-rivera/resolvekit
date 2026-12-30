"""The rule for a day that a caller gives as ``as_of``."""

from __future__ import annotations

import re
import sys
from datetime import date, datetime
from numbers import Real
from typing import Any

from resolvekit._core.util.lookup_input import coerce_lookup_input

_YEAR_DIGITS = 4
# Python reads a week without a weekday as its Monday.
_ISO_WEEK = re.compile(r"\d{4}-?W\d\d(?!-?\d)")
# How many of each NumPy unit fit in a day. A finer unit always does.
_UNITS_IN_A_DAY = {"Y": 0, "M": 0, "W": 0, "D": 1, "h": 24, "m": 1440, "s": 86_400}


def coerce_as_of(value: date | str | None, *, of_groups: bool = False) -> date | None:
    """Coerce an ``as_of`` argument to ``datetime.date``.

    ISO strings such as ``"2020-01-01"``, ``datetime`` and ``numpy.datetime64`` lose
    their time, and ``date`` passes through. A year, a month or a week raises
    ``ValueError``, because the caller has to choose the day.

    Args:
        value: The argument.
        of_groups: Whether the date chooses the members of a group. The error for a
            year then says which day the World Bank uses for it.

    Raises:
        TypeError: If *value* is of another type.
        ValueError: If *value* is not a day.
    """
    if isinstance(value, datetime):
        if value != value:  # noqa: PLR0124 - pandas.NaT is a datetime
            raise ValueError(f"as_of={value!r} is not a date")
        try:
            return value.date()
        except NotImplementedError as e:  # pandas, for a year that Python lacks.
            raise ValueError(f"as_of={value!r} is not a date") from e
    if value is None or isinstance(value, date):
        return value
    if isinstance(value, (str, Real)) and not isinstance(value, bool):
        text = coerce_lookup_input(value) or ""
        if len(text) == _YEAR_DIGITS and text.isdecimal():
            message = (
                f"as_of={value!r} is a year. Choose a day in it, because the answer can "
                f'change during a year: as_of="{text}-12-31" is the end of {text}.'
            )
            if of_groups:
                message += (
                    " The World Bank's table of income groups by data year gives for "
                    f'{text} the groups in force on as_of="{int(text) + 1}-07-01".'
                )
            raise ValueError(message)
    if isinstance(value, str):
        if _ISO_WEEK.match(value):
            raise _too_long(value)
        try:
            return datetime.fromisoformat(value).date()
        except ValueError as e:
            raise ValueError(
                f"as_of={value!r} is not a valid ISO date; "
                "expected a datetime.date or an ISO-8601 string like '2020-01-01'"
            ) from e
    numpy = sys.modules.get("numpy")
    if numpy is not None and isinstance(value, numpy.datetime64):
        check_day_unit(value, of_groups=of_groups)
        day = value.astype("datetime64[D]").tolist()
        if not isinstance(day, date):  # NaT, or a year that Python has no date for.
            raise ValueError(f"as_of={value!r} is not a date")
        return day
    raise TypeError(
        f"as_of must be a datetime.date or ISO-8601 string, got {type(value).__name__}"
    )


def check_day_unit(values: Any, *, of_groups: bool = False) -> None:
    """Refuse a NumPy ``datetime64`` scalar or array whose unit is longer than a day.

    NumPy would turn a year into 1 January. NaT stands for no date in any unit.

    Raises:
        ValueError: If a value is not NaT and its unit is longer than a day.
    """
    import numpy as np

    unit, count = np.datetime_data(values.dtype)
    if count <= _UNITS_IN_A_DAY.get(unit, count):
        return
    values = np.atleast_1d(values)
    held = values[~np.isnat(values)]
    if not held.size:
        return
    if unit == "Y":
        # Raises the error of a year in text.
        coerce_as_of(str(held[0]), of_groups=of_groups)
    raise _too_long(held[0])


def _too_long(value: Any) -> ValueError:
    return ValueError(
        f"as_of={value!r} is longer than a day, and the answer can change during "
        "it. Choose a day, such as '2020-01-31'"
    )
