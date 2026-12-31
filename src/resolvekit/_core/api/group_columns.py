"""Columns of values and dates for ``Group.contains`` and ``group_of``.

A column is held as its distinct entries and a small number for each row, so that the
work on names and dates is done once for each distinct entry. pandas, NumPy and Polars
columns stay arrays from the input to the answer. Lists need none of these packages.
"""

from __future__ import annotations

import sys
from bisect import bisect_right
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from datetime import date
from types import MappingProxyType
from typing import Any, NamedTuple

from resolvekit._core.api.bulk.native import (
    _build_native,
    _BulkInput,
    _capture_input,
    _detect_input_kind,
    _to_plain_list,
    _validate_numpy_column,
)
from resolvekit._core.util.dates import check_day_unit, coerce_as_of
from resolvekit._core.util.lookup_input import coerce_lookup_input
from resolvekit._core.util.pandas_text import text_dtype
from resolvekit._core.util.row_notes import counted

# Rows that an array operation reads at a time. The buffers of NumPy and pandas grow
# with this number and not with the column.
_CHUNK = 32_768

# A text, or None for a missing value, and the position of a period.
type Cell = tuple[str | None, int]


class Coded(NamedTuple):
    """An array column as the position of each row in a list of entries.

    Attributes:
        codes: The position for each row, as a NumPy array or a Polars column. A
            missing value can have the position -1.
        entries: The entries. A categorical column can have some that no row has.
        counts: Number of rows for each position that occurs, in order of the rows.
    """

    codes: Any
    entries: list[Any]
    counts: dict[int, int]


class Column(NamedTuple):
    """A column of values as text, or one value.

    Attributes:
        batch: The input without its rows, or None for one value.
        rows: The text of each row, or its position in ``texts``.
        texts: The text for each position. None if ``rows`` has the texts.
        counts: Number of rows with each text, in order of the rows. A missing value
            has no text.
    """

    batch: _BulkInput | None
    rows: Any
    texts: list[str | None] | None
    counts: Counter[str]

    @classmethod
    def of(cls, values: Any) -> Column:
        """Read a value or a column, in any shape that ``bulk()`` takes."""
        if isinstance(values, str) or not isinstance(values, Iterable):
            text = coerce_lookup_input(values)
            return cls(None, [text], None, Counter([text] if text is not None else []))
        kind, raw = _detect_input_kind(values)
        if kind == "numpy":
            _validate_numpy_column(raw)
        coded = _coded(kind, raw)
        if coded is None:
            batch = _BulkInput(kind, [], keys=list(raw) if kind == "dict" else None)
            items = raw
            if kind == "dict":
                items = raw.values()
            elif kind not in ("list", "tuple"):
                batch = _capture_input(raw)
                items = batch.items
            rows = _texts(items)
            tally: Counter[Any] = Counter(rows)
            tally.pop(None, None)
            return cls(batch, rows, None, tally)
        batch = _BulkInput(
            kind, [], index=getattr(raw, "index", None), name=getattr(raw, "name", None)
        )
        texts: list[str | None] = [None] * len(coded.entries)
        counts = Counter()
        for position, count in coded.counts.items():
            if (text := coerce_lookup_input(coded.entries[position])) is not None:
                texts[position] = text
                counts[text] += count
        return cls(batch, coded.codes, texts, counts)

    def answer(
        self, answers: Mapping[str, Any], *, item: type[bool] | type[str]
    ) -> Any:
        """Return the answer for each row, in the shape of the input.

        Args:
            answers: The answer for a text. A text that is not there, and a missing
                value, give False or None.
            item: The type of an answer.
        """
        missing = False if item is bool else None
        if self.texts is None:
            table = {**dict.fromkeys((None, *self.counts), missing), **answers}
            return self._build(map(table.__getitem__, self.rows), item)
        found = [
            missing if text is None else answers.get(text, missing)
            for text in self.texts
        ]
        return self._take([*found, missing], self.rows, item)

    @property
    def size(self) -> int:
        """The number of rows."""
        return len(self.rows)

    def number(self, count: int) -> str:
        """Say a number of rows."""
        return counted(count, "value" if self.batch is None else "row")

    def _build(self, answers: Iterable[Any], item: type[bool] | type[str]) -> Any:
        if self.batch is None:
            [answer] = answers
            return answer
        if self.batch.kind == "tuple":
            return tuple(answers)
        return _build_native(list(answers), self.batch, item=item)

    def _take(self, table: list[Any], codes: Any, item: type[bool] | type[str]) -> Any:
        """Return the entry of a table for each code, as an array column."""
        assert self.batch is not None
        if self.batch.kind == "polars":
            import polars as pl

            dtype = pl.Boolean if item is bool else pl.String
            found = pl.Series(self.batch.name or "", table, dtype=dtype)
            return found.gather(codes)
        import numpy as np

        if self.batch.kind == "pandas" and item is str:
            import pandas as pd

            found = pd.array(table, dtype=text_dtype()).take(codes)
            return pd.Series(
                found, index=self.batch.index, name=self.batch.name, copy=False
            )
        dtype = bool if item is bool else object
        entries = np.empty(len(table), dtype=dtype)
        entries[:] = table
        answers = entries[codes]
        if self.batch.kind == "numpy":
            return answers
        import pandas as pd

        return pd.Series(
            answers,
            index=self.batch.index,
            name=self.batch.name,
            dtype=dtype,
            copy=False,
        )


class Periods(NamedTuple):
    """The periods in which no group of a list changes, and the one of each row.

    Attributes:
        days: One day in each period, in order.
        rows: The position of the period of each row, as a list or a NumPy array. A
            missing date has the position after the last one.
    """

    days: list[date]
    rows: Any


class DatedColumn(NamedTuple):
    """A column of values, with a date for each row.

    Attributes:
        column: The values.
        counts: Number of rows for each text and period. The text of a missing value
            is None.
        codes: A number for the text and the period of each row. None if the column
            is no array.
        cells: The text and the period for each number that occurs.
        size: One more than the highest number.
        periods: The period of each row, if the column is no array.
    """

    column: Column
    counts: Mapping[Cell, int]
    codes: Any = None
    cells: Mapping[int, Cell] = MappingProxyType({})
    size: int = 0
    periods: Any = None

    @classmethod
    def of(cls, column: Column, periods: Periods) -> DatedColumn:
        """Combine each value with its date."""
        width = len(periods.days) + 1
        rows, dated = column.rows, periods.rows
        if column.texts is None or (numpy := _numpy()) is None:
            if column.texts is not None:  # A Polars column without NumPy.
                texts = column.texts
                rows = [texts[code] for code in rows]
                column = Column(column.batch, rows, None, column.counts)
            dated = dated if isinstance(dated, list) else dated.tolist()
            return cls(column, Counter(zip(rows, dated, strict=True)), periods=dated)
        rows = rows if isinstance(rows, numpy.ndarray) else rows.to_numpy()
        # A missing value has the code -1, and comes first here.
        size = (len(column.texts) + 1) * width
        whole = numpy.int32 if size < 2**31 else numpy.int64
        codes = numpy.empty(len(rows), whole)
        numpy.multiply(rows, width, out=codes, dtype=whole, casting="unsafe")
        codes += width
        codes += numpy.asarray(dated, dtype=_smallest(width, numpy))
        if size <= max(len(rows), _CHUNK):
            tally = _tally(codes, size, numpy)
            numbers = kept = numpy.flatnonzero(tally)
            tally = tally[kept]
        else:
            # Most combinations do not occur. A table of all of them would be large.
            kept, codes, tally = numpy.unique(
                codes, return_inverse=True, return_counts=True
            )
            size = len(kept)
            numbers = numpy.arange(size)
        texts = [None, *column.texts]
        found = zip(numbers.tolist(), kept.tolist(), tally.tolist(), strict=True)
        counts: dict[Cell, int] = {}
        cells: dict[int, Cell] = {}
        for number, combined, rows_held in found:
            position, period = divmod(combined, width)
            cells[number] = cell = (texts[position], period)
            counts[cell] = counts.get(cell, 0) + rows_held
        return cls(column, counts, codes, cells, size)

    def answer(self, answers: Mapping[Cell, str | None]) -> Any:
        """Return the answer for each row, in the shape of the input."""
        if self.codes is None:
            rows = zip(self.column.rows, self.periods, strict=True)
            return self.column._build(map(answers.get, rows), str)
        table: list[str | None] = [None] * self.size
        for number, cell in self.cells.items():
            table[number] = answers.get(cell)
        return self.column._take(table, self.codes, str)

    def in_order(self, cells: Collection[Cell]) -> list[str]:
        """Return the texts of some of the cells, in the order of their first rows."""
        if not cells:
            return []
        if self.codes is None:
            return [
                *dict.fromkeys(
                    t for t, p in self.counts if t is not None and (t, p) in cells
                )
            ]
        import numpy as np

        texts = [*{text for text, _ in cells if text is not None}]
        # One number for each text, and -1 for a row of any other cell.
        order = {text: position for position, text in enumerate(texts)}
        table = np.full(self.size, -1, np.int32)
        for number, (text, period) in self.cells.items():
            if text is not None and (text, period) in cells:
                table[number] = order[text]
        found = _first_seen(self.codes, len(texts), table=table)
        return [texts[position] for position in found]


def read_dates(as_of: Any, rows: int, changes: Iterable[date]) -> Periods:
    """Read a column of dates, one for each row.

    Args:
        as_of: The dates.
        rows: Number of values that they belong to.
        changes: The days on which a group can change.

    Raises:
        TypeError: If a value is no date, text or missing value.
        ValueError: If the length differs, or a value is no date, or is longer than
            a day.
    """
    if len(as_of) != rows:
        raise ValueError(
            f"as_of has {len(as_of):,} dates for {rows:,} values; "
            "pass one date, or one for each value"
        )
    starts = sorted({*changes} - {date.min})
    days = [date.min, *starts]

    def period(value: Any) -> int:
        day = read_date(value)
        return len(days) if day is None else bisect_right(starts, day)

    if (times := _datetimes(as_of)) is not None:
        check_day_unit(times, of_groups=True)
        return Periods(days, _periods_of(times, starts))
    pandas = sys.modules.get("pandas")
    if pandas is not None and isinstance(as_of, pandas.Series):
        coded = _coded_pandas(as_of, objects=("string", "date"), numbers=False)
        if coded is not None:
            import numpy as np

            table = np.full(len(coded.entries) + 1, len(days), _smallest(len(days), np))
            for position in coded.counts:
                table[position] = period(coded.entries[position])
            return Periods(days, table[coded.codes])
    items = _to_plain_list(as_of)
    by_item = {item: period(item) for item in dict.fromkeys(items)}
    return Periods(days, [*map(by_item.__getitem__, items)])


def read_date(value: Any) -> date | None:
    """Read one date. None, NaN, NaT and ``pandas.NA`` give None.

    Raises:
        TypeError: If the value is something else, such as a pandas ``Period``.
        ValueError: If the text is no date, or the value is longer than a day.
    """
    [value] = _to_plain_list([value])
    return coerce_as_of(value, of_groups=True)


def _texts(items: Collection[Any]) -> Collection[str | None]:
    """Return the text of each item. Each distinct item is read once."""
    if {*map(type, items)} <= {str, type(None)}:
        return items
    # True, 1 and 1.0 are equal, and only the numbers have a text.
    try:
        read = {
            one: coerce_lookup_input(one[1])
            for one in dict.fromkeys(zip(map(type, items), items, strict=True))
        }
    except TypeError:
        # Raises the error of the first row that has one, or reads what has no hash.
        return [coerce_lookup_input(item) for item in items]
    return [*map(read.__getitem__, zip(map(type, items), items, strict=True))]


def _coded(kind: str, values: Any) -> Coded | None:
    """Split an array column. None for what has to be read row by row."""
    if kind == "polars":
        return _coded_polars(values)
    pandas = sys.modules.get("pandas")
    if pandas is None or kind not in ("pandas", "numpy"):
        return None
    if kind == "numpy":
        dtype = object if values.dtype.kind in "OU" else None
        values = pandas.Series(values, dtype=dtype, copy=False)
    return _coded_pandas(values, objects=_TEXT_OR_NUMBER)


# What ``pandas.api.types.infer_dtype`` says of objects whose equal values have the
# same text. True is equal to 1, so booleans are not among them.
_TEXT_OR_NUMBER = ("string", "integer", "floating", "mixed-integer-float")


def _coded_pandas(
    values: Any, *, objects: Collection[str], numbers: bool = True
) -> Coded | None:
    """Split a pandas column.

    Args:
        values: The column.
        objects: The kinds of objects that a column of them may hold.
        numbers: Whether to split a column with a numeric dtype.
    """
    import numpy as np
    import pandas as pd

    dtype = values.dtype
    if isinstance(dtype, pd.CategoricalDtype):
        codes = values.array.codes
        entries = values.cat.categories.tolist()
        tally = _tally(codes, len(entries), np, missing=True)
        present = int(np.count_nonzero(tally))
        order = _first_seen(codes, present)
        return Coded(codes, entries, {one: int(tally[one]) for one in order})
    if isinstance(dtype, pd.StringDtype):
        # The strings that Python holds are an array already.
        array = values.array
        if dtype.storage == "python":
            array = values.to_numpy(dtype=object)
    elif isinstance(dtype, pd.ArrowDtype) and dtype.type is str:
        array = values.array
    elif dtype.kind == "O" and isinstance(dtype, np.dtype):
        array = values.to_numpy()
        if pd.api.types.infer_dtype(array, skipna=True) not in objects:
            return None
    elif (
        numbers
        and pd.api.types.is_numeric_dtype(dtype)
        and not pd.api.types.is_bool_dtype(dtype)
        and dtype.kind in "iuf"
    ):
        array = values.array
    else:
        return None

    codes = np.empty(len(array), np.int32)
    positions: dict[Any, int] = {}
    counts: Counter[int] = Counter()
    for start in range(0, len(array), _CHUNK):
        found, entries = pd.factorize(array[start : start + _CHUNK])
        # The last place is for -1, which stands for a missing value.
        table = np.full(len(entries) + 1, -1, np.int32)
        table[:-1] = [positions.setdefault(e, len(positions)) for e in entries.tolist()]
        codes[start : start + _CHUNK] = table[found]
        tally = np.bincount(found + 1, minlength=len(table))[1:]
        for position, count in zip(table[:-1].tolist(), tally.tolist(), strict=True):
            counts[position] += count
    return Coded(codes, [*positions], dict(counts))


def _coded_polars(values: Any) -> Coded | None:
    import polars as pl

    dtype = values.dtype
    codes = values
    if dtype in (pl.Categorical, pl.Enum):
        codes = values.to_physical()
    elif dtype != pl.String and not dtype.is_numeric():
        return None
    if values.is_empty():
        return None  # Polars keeps the type of the entries when it replaces nothing.
    first = codes.arg_unique().sort()
    entries = values.gather(first).to_list()
    positions = pl.int_range(len(entries), dtype=pl.UInt32, eager=True)
    codes = codes.replace_strict(codes.gather(first), positions, return_dtype=pl.UInt32)
    numpy = sys.modules.get("numpy")
    if numpy is None:
        counts = codes.unique_counts().to_list()
    else:
        counts = _tally(codes.to_numpy(), len(entries), numpy).tolist()
    return Coded(codes, entries, dict(enumerate(counts)))


def _tally(codes: Any, size: int, numpy: Any, *, missing: bool = False) -> Any:
    """Count the rows for each code. With ``missing``, leave out the code -1."""
    counts = numpy.zeros(size + missing, numpy.int64)
    step = max(_CHUNK, size)
    for start in range(0, len(codes), step):
        chunk = codes[start : start + step]
        if missing:
            chunk = chunk.astype(numpy.int64) + 1
        counts += numpy.bincount(chunk, minlength=len(counts))
    return counts[1:] if missing else counts


def _first_seen(codes: Any, wanted: int, *, table: Any = None) -> list[int]:
    """Return the distinct codes in the order of their first rows, without -1.

    Args:
        codes: A NumPy array.
        wanted: How many there are. The search ends when it has found them.
        table: The code to use in place of each one.
    """
    import numpy as np

    seen: dict[int, None] = {}
    for start in range(0, len(codes), _CHUNK):
        if len(seen) >= wanted:
            break
        chunk = codes[start : start + _CHUNK]
        if table is not None:
            chunk = table[chunk]
        found, first = np.unique(chunk[chunk >= 0], return_index=True)
        seen.update(dict.fromkeys(found[np.argsort(first)].tolist()))
    return [*seen]


def _datetimes(as_of: Any) -> Any:
    """Return a column of datetimes as a NumPy array of local times, or None."""
    if isinstance(as_of, (list, tuple)) or (numpy := _numpy()) is None:
        return None
    if isinstance(as_of, numpy.ndarray):
        return as_of if as_of.dtype.kind == "M" and as_of.ndim == 1 else None
    pandas, polars = sys.modules.get("pandas"), sys.modules.get("polars")
    unit = None
    # The local time stays when the time zone goes.
    if pandas is not None and isinstance(as_of, pandas.Series):
        if not pandas.api.types.is_datetime64_any_dtype(as_of):
            return None
        if isinstance(as_of.dtype, pandas.ArrowDtype) and as_of.dtype.type is date:
            # Arrow's dates have no time zone, and pandas raises when asked for it.
            as_of = as_of.astype("timestamp[ms][pyarrow]")
        as_of = as_of.dt.tz_localize(None) if as_of.dt.tz is not None else as_of
        unit = None if isinstance(as_of.dtype, numpy.dtype) else "datetime64[us]"
    elif polars is not None and as_of.dtype == polars.Datetime:
        as_of = as_of.dt.replace_time_zone(None)
    elif polars is None or as_of.dtype != polars.Date:
        return None
    return as_of.to_numpy() if unit is None else as_of.to_numpy(dtype=unit)


def _periods_of(times: Any, starts: list[date]) -> Any:
    """Return the position of the period of each time, by the days that start one."""
    import numpy as np

    if np.datetime_data(times.dtype)[0] in ("ps", "fs", "as"):
        times = times.astype("datetime64[us]")  # NumPy cannot compare all with days.
    days = np.array(starts, "datetime64[D]")
    unit = np.promote_types(days.dtype, times.dtype)
    # Nanoseconds end in 2262, and a list can change in 9999. A day that the unit cannot
    # hold is before or after every time in the column. The lowest integer is NaT.
    a_day = int(np.diff(np.array([0, 1], days.dtype).astype(unit)).astype(np.int64)[0])
    limits = np.iinfo(np.int64)
    span = [(limits.min + 1) // a_day, limits.max // a_day]
    passed, end = np.searchsorted(days.astype(np.int64), span, side="right").tolist()
    days = days[passed:end].astype(unit)
    periods = np.empty(len(times), _smallest(len(starts) + 1, np))
    for start in range(0, len(times), _CHUNK):
        chunk = times[start : start + _CHUNK]
        found = np.searchsorted(days, chunk, side="right")
        found += passed
        found[np.isnat(chunk)] = len(starts) + 1
        periods[start : start + _CHUNK] = found
    return periods


def _smallest(highest: int, numpy: Any) -> Any:
    """Return the smallest signed integer type for numbers up to the highest one."""
    return numpy.min_scalar_type(-highest - 1)


def _numpy() -> Any:
    """Return NumPy, or None if it is not installed."""
    try:
        import numpy
    except ImportError:
        return None
    return numpy
