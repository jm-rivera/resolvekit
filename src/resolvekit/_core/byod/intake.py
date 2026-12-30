"""Source-agnostic record intake, column-role schema, and namespace guard.

This module owns the first step of the BYOD pipeline:
- ``read_records`` normalizes any supported source into a plain ``list[dict]``.
- ``RecordSchema`` resolves the column-to-role mapping from explicit args + inference.
- ``validate_namespace`` guards against path-traversal before any filesystem ops.
"""

from __future__ import annotations

import contextlib
import csv
import json
import math
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence, Sized
from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal
from functools import cached_property, partial
from numbers import Integral, Real
from pathlib import Path
from typing import Any, Literal, TextIO, cast

from resolvekit._core.errors import RecordProblem, RecordsError
from resolvekit._core.model.entity_attributes import hidden_outputs
from resolvekit._core.util.dates import coerce_as_of
from resolvekit._core.util.decision_csv import SEPARATORS, refuse_other_encodings
from resolvekit._core.util.lookup_input import coerce_lookup_input, is_missing

#: Accepted ``data`` shapes for ``read_records``.
#: duck-typed DataFrames (pandas/polars) are passed as ``Any``; they are
#: dispatched via ``hasattr`` checks, never via type imports.
ByodData = Any

#: The first day of a record, and the first day on which it no longer holds, as ISO
#: dates. None is no limit.
type Period = tuple[str | None, str | None]


@dataclass
class ByodRecord:
    """Normalised per-row representation the builder consumes.

    Treat it as read-only. It is not frozen because a frozen constructor takes
    more than twice as long, and intake builds one record per row.
    """

    entity_id_seed: str | None
    canonical_name: str | None
    aliases: list[str]
    codes: dict[str, str]
    attrs: dict[str, str | int | float | bool]
    entity_type: str | None
    lookup_codes: dict[str, str | Literal[False]] | None = None
    period: Period | None = None


_YEAR = re.compile(r"\d{4}(\.0)?")
_YEAR_LAST = re.compile(r"\d{1,2}[/.-]\d{1,2}[/.-]\d{4}")
_DOMAIN_NAME_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]*")


def validate_namespace(namespace: str) -> str:
    """Return *namespace* if it matches the allowed pattern; else raise ValueError.

    The pattern ``^[a-zA-Z0-9][a-zA-Z0-9_-]*$`` prevents path-traversal
    sequences (``../``, ``/``, etc.) from leaking into entity IDs or cache
    directory paths.

    Args:
        namespace: Candidate namespace string.

    Returns:
        The unchanged *namespace* on match.

    Raises:
        ValueError: When *namespace* does not match the pattern.
    """
    if not _DOMAIN_NAME_RE.fullmatch(namespace):
        raise ValueError(
            f"Invalid namespace {namespace!r}: must match "
            r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$ (no slashes, dots, or leading dashes)"
        )
    return namespace


def is_missing_record_value(value: object) -> bool:
    """Recognize empty cells and blank text."""
    if isinstance(value, str):
        return not value.strip()
    return is_missing(value)


def _cell_values(value: Any) -> Iterable[Any]:
    """Return a cell's values: the items of a list-valued cell, else the cell.

    A list-valued cell is a list, a tuple, or a numpy array, which is how
    DataFrames read from Parquet or Arrow hold list columns. Any other value,
    a dict or set included, is one value.
    """
    numpy = sys.modules.get("numpy")
    if isinstance(value, (list, tuple)) or (
        numpy is not None and isinstance(value, numpy.ndarray)
    ):
        return value
    return (value,)


def _from_numpy(value: Any) -> Any:
    """Unwrap numpy scalars that the numeric ABCs do not cover."""
    numpy = sys.modules.get("numpy")
    if numpy is None or not isinstance(value, (numpy.bool_, numpy.datetime64)):
        return value
    if isinstance(value, numpy.bool_):
        return bool(value)
    item = value.item()
    if not isinstance(item, date):
        # Units finer than microseconds, the pandas default, unwrap to integers.
        micros = value.astype("datetime64[us]")
        item = micros.item() if micros == value else None
    return item if isinstance(item, date) else str(value)


def _attribute_value(column: str, value: object) -> str | int | float | bool:
    """Convert a non-empty cell to a storable scalar."""
    if isinstance(value, (str, bool)):
        return value
    if type(value) is not float and isinstance(value, Integral):
        return int(value)
    if isinstance(value, (float, Real, Decimal)):
        number = float(value)
        if math.isfinite(number):
            return number
    scalar = _from_numpy(value)
    if isinstance(scalar, (date, time)):
        return scalar.isoformat()
    if isinstance(scalar, (str, bool)):
        return scalar
    raise ValueError(
        f"attribute column {column!r} must contain a finite scalar value, "
        f"got {type(value).__name__}"
    )


def _cell_text(column: str, value: object) -> str:
    """Convert a non-empty ID, name, alias, code or type to text.

    A dataframe column of whole numbers becomes floats once a value is missing, so
    ``250.0`` reads as ``"250"``.
    """
    if isinstance(value, (str, bool)) or type(value) is int:
        return str(value)
    found = type(value).__name__
    if isinstance(value, (Real, Decimal)):
        if value not in (math.inf, -math.inf):
            # numpy counts a duration as an integer, but it is no number.
            with contextlib.suppress(TypeError):
                return coerce_lookup_input(value) or str(value)
            return str(value)
        found = str(value)
    elif not (
        isinstance(value, Sized)  # A container or bytes.
        or type(value).__str__ is object.__str__
    ):
        return str(value)
    raise ValueError(
        f"column {column!r} must contain a value that can be written as text, "
        f"got {found}"
    )


def _cell_day(column: str, value: Any, *, after: date | None = None) -> date:
    """Read a non-empty cell as ``as_of`` is read. The day must follow *after*."""
    if isinstance(value, str):
        value = value.strip()
    try:
        day = coerce_as_of(value)
    except (TypeError, ValueError):
        day = None
    if day is None:
        message = (
            f"column {column!r} must contain a day, such as '2019-01-31', got {value!r}"
        )
        text = str(value)
        if _YEAR.fullmatch(text):
            message += f". For the start of the year, write '{text[:4]}-01-01'"
        elif _YEAR_LAST.fullmatch(text):
            message += (
                ". Write the year first, then the month and the day. pandas reads such "
                "text with to_datetime(column, dayfirst=True) if the day comes first"
            )
        raise ValueError(message)
    if after is not None and day <= after:
        raise ValueError(
            f"column {column!r} must contain a day after {after}, on which the record "
            f"starts to hold, got {day}"
        )
    return day


def _stored[T](
    convert: Callable[[str, Any], T],
    column: str,
    value: object,
    faults: list[tuple[str, str]] | None,
) -> T | None:
    """Convert a cell. Add a value that cannot be stored to *faults*, or raise."""
    try:
        return convert(column, value)
    except ValueError as exc:
        if faults is None:
            raise
        if column not in dict(faults):
            faults.append((column, str(exc)))
        return None


def _as_text(column: object) -> str:
    """Return a column name as it is stored. An enum of strings gives its value."""
    return str.__str__(column) if isinstance(column, str) else str(column)


def lacks_ids(rows: Iterable[Mapping[str, Any]], column: str | None) -> bool:
    """Whether the position of some row gives its entity the ID.

    Without a column, the keys of a dictionary of records are the IDs.
    """
    return any(is_missing_record_value(row.get(column or "__id__")) for row in rows)


def missing_declared_ids(
    rows: list[dict[str, Any]], column: str
) -> list[RecordProblem]:
    """Find the records with no value in the ID column."""
    problems = []
    for index, row in enumerate(rows):
        value = row.get(column)
        if (type(value) is str and value.strip()) or not is_missing_record_value(value):
            continue
        fault = "is null or blank" if column in row else "is missing"
        problems.append(
            RecordProblem(index, column, "missing_id", f"ID column {column!r} {fault}")
        )
    return problems


def _record_rows(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """Return the rows, and refuse those that do not map column names to values."""
    records: list[dict[str, Any]] = []
    problems = []
    for index, row in enumerate(rows):
        if isinstance(row, (dict, Mapping)):
            records.append(cast("dict[str, Any]", row))
        elif hasattr(row, "keys") and hasattr(row, "__getitem__"):
            # As dict() does, read a pandas Series or a sqlite3.Row by its keys.
            records.append(dict(row))
        else:
            message = (
                f"expected a dict of column names and values, got {type(row).__name__}"
            )
            problems.append(RecordProblem(index, None, "invalid_value", message))
    if problems:
        raise RecordsError(problems)
    return records


def _dict_to_rows(mapping: dict) -> list[dict[str, Any]]:
    """Expand a ``{key: record}`` dict into a row list, injecting ``__id__``."""
    rows = _record_rows(mapping.values())
    return [{**row, "__id__": key} for key, row in zip(mapping, rows, strict=True)]


def named_columns(*given: str | list[str] | dict[str, str] | None) -> list[str]:
    """Return the columns in arguments that take a name, a list or ``{system: column}``."""
    columns: list[str] = []
    for one in given:
        if isinstance(one, str):
            columns.append(one)
        elif isinstance(one, dict):
            columns.extend(one.values())
        else:
            columns.extend(one or ())
    return columns


def read_records(
    data: ByodData, *, columns: Sequence[str] = (), strict_columns: bool = False
) -> list[dict[str, Any]]:
    """Read records from any supported source into a list of row dicts.

    Supported sources:

    - ``list[dict]``: used as-is.
    - ``dict`` (id to record mapping): each value becomes a row. The key is
      injected as ``"__id__"`` so callers can promote it to the id column.
    - CSV / JSON / JSONL file path (``str`` or ``pathlib.Path``):
        - ``.csv``: parsed with ``csv.DictReader``. Commas, semicolons or tabs may
          separate the columns.
        - ``.json``: loaded as a JSON array or object (same dict-of-dicts rule).
        - ``.jsonl``: one JSON object per line.
    - Pandas DataFrame: detected via ``hasattr(data, "to_dict")``;
      converted with ``data.to_dict("records")``.
    - Polars DataFrame: detected via ``hasattr(data, "iter_rows")``;
      converted with ``list(data.iter_rows(named=True))``.

    Pandas and polars are never imported, which keeps them optional.

    Args:
        data: Any of the supported source shapes.
        columns: Names of columns that the caller will read. The separator of a CSV
            file is the first one that finds any of them in the header.
        strict_columns: Reject duplicate columns before mapping file records.

    Returns:
        A ``list`` of plain ``dict[str, Any]`` row objects.

    Raises:
        ValueError: For an unsupported file extension or a malformed file.
        RecordsError: If a row is not a mapping, or a CSV row has more cells than
            the header.
    """
    # Check iter_rows first, because polars DataFrames
    # expose BOTH iter_rows and to_dict (the latter taking no arguments in polars).
    if hasattr(data, "iter_rows"):
        return list(data.iter_rows(named=True))  # type: ignore[union-attr]

    if hasattr(data, "to_dict") and not isinstance(data, dict):
        return data.to_dict("records")  # type: ignore[union-attr]

    if isinstance(data, list):
        return _record_rows(data)

    if isinstance(data, dict):
        return _dict_to_rows(data)

    return _read_file(Path(data), columns=columns, strict_columns=strict_columns)


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("JSON record contains duplicate keys")
    return row


def _check_row_lengths(rows: list[dict[Any, Any]], header: Sequence[str]) -> None:
    """Refuse CSV rows with more cells than the header, and drop blank extra cells.

    ``csv.DictReader`` keeps the extra cells of a row under the key None. An unquoted
    comma in a value makes one, and moves the cells after it to the wrong columns.
    """
    problems = []
    for index, row in enumerate(rows):
        extra = row.pop(None, ())
        if any(cell.strip() for cell in extra):
            message = (
                f"the row has {len(header) + len(extra)} cells and the header has "
                f"{len(header)}. A value that holds a separator needs quotation marks"
            )
            problems.append(RecordProblem(index, None, "invalid_value", message))
    if problems:
        raise RecordsError(problems)


def _separator(file: TextIO, columns: Sequence[str]) -> str:
    """Return the separator that finds any of *columns* in the header, or a comma."""
    for separator in SEPARATORS:
        file.seek(0)
        with contextlib.suppress(csv.Error):
            header = next(csv.reader(file, delimiter=separator, strict=True), [])
            if any(column in header for column in columns):
                return separator
    return ","


def _read_csv(
    path: Path, *, encoding: str, columns: Sequence[str]
) -> tuple[list[dict[Any, Any]], Sequence[str]]:
    """Return the rows and the header of a CSV file.

    Raises:
        ValueError: If the file is not UTF-8, a quotation mark is out of place, or two
            columns have a name.
            One that is never closed would make the rest of the file one value.
    """
    with refuse_other_encodings(path), path.open(newline="", encoding=encoding) as fh:
        separator = _separator(fh, columns)
        fh.seek(0)
        reader = csv.DictReader(fh, delimiter=separator, strict=True)
        try:
            header = reader.fieldnames or ()
            rows: list[dict[Any, Any]] = list(reader)
        except csv.Error as exc:
            fh.seek(0)
            line = _unreadable_line(fh, separator)
            raise ValueError(
                f"{path.name}: the record that starts on line {line} cannot be read "
                f"({exc}). Check its quotation marks; one inside a value is written twice"
            ) from exc
    # Excel pads the header with blank names.
    repeated = sorted(
        {name for name in header if name.strip() and header.count(name) > 1}
    )
    if repeated:
        names = ", ".join(map(repr, repeated))
        raise ValueError(f"{path.name}: duplicate column names: {names}")
    return rows, header


def _unreadable_line(file: TextIO, separator: str) -> int:
    """Return the line on which the first record that is not valid CSV starts."""
    # DictReader passes over empty lines without saying so.
    reader = csv.reader(file, delimiter=separator, strict=True)
    line = 1
    with contextlib.suppress(csv.Error):
        for _ in reader:
            line = reader.line_num + 1
    return line


def _read_file(
    path: Path, *, columns: Sequence[str], strict_columns: bool
) -> list[dict[str, Any]]:
    """Read a CSV, JSON, or JSONL file into a list of row dicts."""
    suffix = path.suffix.lower()
    # Excel starts a "CSV UTF-8" file with a byte order mark.
    encoding = "utf-8-sig"

    if suffix == ".csv":
        rows, header = _read_csv(path, encoding=encoding, columns=columns)
        if strict_columns and len(header) != len(set(header)):
            raise ValueError("CSV file contains duplicate column names")
        _check_row_lengths(rows, header)
        return rows

    hook = _unique_fields if strict_columns else None

    if suffix == ".json":
        with refuse_other_encodings(path):
            text = path.read_text(encoding=encoding)
        raw = json.loads(text, object_pairs_hook=hook)
        if isinstance(raw, list):
            return _record_rows(raw)
        if isinstance(raw, dict):
            return _dict_to_rows(raw)
        raise ValueError(
            f"JSON file must contain a list or object of records, got {type(raw).__name__}"
        )

    if suffix == ".jsonl":
        with refuse_other_encodings(path):
            text = path.read_text(encoding=encoding)
        rows = []
        # str.splitlines() also splits at characters that a JSON string may hold.
        for index, line in enumerate(text.split("\n")):
            if not (stripped := line.strip()):
                continue
            try:
                rows.append(json.loads(stripped, object_pairs_hook=hook))
            except json.JSONDecodeError as exc:
                # The empty lines give the error the line number in the file.
                raise json.JSONDecodeError(
                    exc.msg, "\n" * index + line, index + line.index(stripped) + exc.pos
                ) from None
        return _record_rows(rows)

    raise ValueError(
        f"Unsupported file extension {suffix!r}. Supported: .csv, .json, .jsonl"
    )


def _code_remedy(system: str, column: str) -> str:
    """Say what to do about a code whose name ``to=`` reads as something else."""
    if hidden_outputs(attributes=[system]):
        other = f"my_{system.replace(':', '_')}"
        return f"use another name, such as {{{other!r}: {column!r}}}"
    remedy = "declare the column as an attribute"
    if system == "numeric":
        remedy += ", or call the code 'iso_numeric' if it holds ISO 3166-1 numbers"
    return remedy


@dataclass(frozen=True)
class RecordSchema:
    """Resolved column-to-role mapping for a record set.

    Attributes:
        id: Column name whose values become entity_id seeds, or None (auto-seq).
        names: Canonical name column(s).
        aliases: Alias column names.
        codes: ``{system: column}`` mapping.
        attrs: List of attribute columns, ``"rest"`` (all unlisted), or None.
        entity_type: Column name (``entity_type_is_literal=False``) or a literal
            string to stamp on every entity (``entity_type_is_literal=True``).
        entity_type_is_literal: True when ``entity_type`` is a fixed string.
        ids_required: False when no row creates an entity. An ID that cannot be
            stored then counts as empty.
        names_required: False when, besides, rows link by codes alone. A name that
            cannot be stored then counts as empty.
        valid_from: Column of the first day on which a record holds, or None.
        valid_until: Column of the first day on which it no longer holds, or None.
    """

    id: str | None
    names: list[str]
    aliases: list[str]
    codes: dict[str, str]  # system -> column
    attrs: list[str] | Literal["rest"] | None
    entity_type: str | None
    entity_type_is_literal: bool
    lookup_codes: dict[str, str] | None = None
    ids_required: bool = True
    names_required: bool = True
    valid_from: str | None = None
    valid_until: str | None = None

    @classmethod
    def resolve(
        cls,
        rows: list[dict[str, Any]],
        *,
        name: str | list[str],
        id: str | None = None,
        aliases: str | list[str] | None = None,
        codes: list[str] | dict[str, str] | None = None,
        attrs: list[str] | Literal["rest"] | None = None,
        entity_type: str | None = None,
        entity_type_is_literal: bool | None = None,
        columns: dict[str, str] | None = None,
        known_systems: frozenset[str] = frozenset(),
        link_on: list[str] | None = None,
        lookup_codes: dict[str, str] | None = None,
        explicit_links: frozenset[str] | None = None,
        creates: bool = True,
        valid_from: str | None = None,
        valid_until: str | None = None,
    ) -> RecordSchema:
        """Resolve a ``RecordSchema`` from user-supplied role arguments.

        The column universe is the UNION of keys across ALL rows of *rows* (or
        *columns* if supplied).  A column absent from a particular row at runtime
        produces no link/code for that row and routes it to ``on_miss``; it does
        not invalidate the schema.  Inference: any column whose name is in
        *known_systems* is treated as a code when *codes* is omitted.  All other
        columns are dropped unless ``attrs="rest"``.

        The ``name`` column(s) are NEVER inferred as attrs, even with
        ``attrs="rest"``.

        Args:
            rows: The already-read row list. The union of all rows' keys defines
                the available column set for schema inference.
            name: Required canonical name column or list of columns. The
                first non-empty column names the row.
            id: Column whose values become entity_id seeds.  Auto-sequence when
                ``None``.
            aliases: Alias column name(s).
            codes: Explicit code columns.  In list form, ``["iso3"]``,
                the system name is the column name.  Dict form,
                ``{"iso3": "country_code"}``, maps system to column.
            attrs: Explicit attribute columns, ``"rest"`` (keep all unlisted), or
                ``None`` (drop unlisted).
            entity_type: Column name or a fixed literal to stamp on all entities.
            entity_type_is_literal: When specified, select a literal or column
                explicitly. Otherwise infer the role from the available columns.
            columns: ``{role_or_system: column}`` rename override applied before
                role resolution.
            known_systems: System names used as inference hints for code columns
                when *codes* is omitted.
            creates: Whether a row can create an entity, which needs a name and an
                ID that can be stored.
            valid_from: Column of the first day on which a record holds.
            valid_until: Column of the first day on which it no longer holds.

        Returns:
            A frozen ``RecordSchema`` instance.

        Raises:
            ValueError: When *name* is missing, a declared column is absent from the
                records, or a code system or attribute has the name of a built-in
                output, or of a code read from another column, that would hide it.
        """
        if not name:
            raise ValueError("'name' is required and must name at least one column")

        # Take the columns of ALL rows, so that ragged
        # record sets (a column present only in later rows, or only in row 0)
        # are recognized correctly.  Per-record extraction still uses
        # row.get(col) and skips absent values. An absent key produces no link
        # or code for that row.
        avail: set[str] = set()
        if rows:
            for row in rows:
                avail.update(row.keys())
        elif columns and link_on is None:
            avail = set(columns.values())

        name_cols: list[str] = [name] if isinstance(name, str) else list(name)

        alias_cols: list[str] = []
        if aliases is not None:
            alias_cols = [aliases] if isinstance(aliases, str) else list(aliases)

        # Apply column rename overrides.
        # columns maps a role or system to a column name in the data. avail holds
        # those column names, so only the role references are remapped, before any
        # validation.
        if columns:
            name_cols = [columns.get(c, c) for c in name_cols]
            if id is not None:
                id = columns.get(id, id)
            alias_cols = [columns.get(c, c) for c in alias_cols]
            if entity_type is not None:
                entity_type = columns.get(entity_type, entity_type)

        # Validate the name column(s) exist. A typo here otherwise surfaces far
        # downstream as an opaque "canonical_name is required for minting".
        mapped_name = (columns or {}).get("name")
        if avail and mapped_name is not None and mapped_name not in avail:
            # A linking schema tolerates an absent name column, but one the
            # caller mapped explicitly must exist.
            raise ValueError(
                f"name column {mapped_name!r} not found in records. "
                f"Available columns: {sorted(avail, key=str)}"
            )
        attr_cols: list[str] = []
        if attrs is not None and attrs != "rest":
            attrs = attr_cols = list(attrs)
        missing_attr = next((c for c in attr_cols if avail and c not in avail), None)
        if missing_attr is not None:
            raise ValueError(
                f"attribute column {missing_attr!r} not found in records. "
                f"Available columns: {sorted(avail, key=str)}"
            )
        for role, column in (("valid_from", valid_from), ("valid_until", valid_until)):
            if column is not None and avail and column not in avail:
                raise ValueError(
                    f"{role} column {column!r} not found in records. "
                    f"Available columns: {sorted(avail, key=str)}"
                )
        if link_on is not None:
            for role, cols in (
                ("id", [] if id is None else [id]),
                ("alias", alias_cols),
            ):
                missing = next((c for c in cols if avail and c not in avail), None)
                if missing is not None:
                    raise ValueError(
                        f"{role} column {missing!r} not found in records. "
                        f"Available columns: {sorted(avail, key=str)}"
                    )
            # A literal ``name`` column follows a remapped one and precedes the
            # fallback columns that name a row without either.
            name_cols = list(dict.fromkeys([name_cols[0], "name", *name_cols[1:]]))
        elif avail:
            missing_name = next((c for c in name_cols if c not in avail), None)
            if missing_name is not None:
                raise ValueError(
                    f"name column {missing_name!r} not found in records. "
                    f"Available columns: {sorted(avail, key=str)}"
                )

        codes_dict: dict[str, str] = {}
        if link_on is not None:
            lookup_codes = {
                system: (columns or {}).get(system, system)
                for system in link_on
                if system != "name"
            }
        if codes is not None:
            if isinstance(codes, dict):
                # In {system: column} form the user named the column, so columns=
                # does not remap it again.
                for system, col in codes.items():
                    mapped_col = (columns or {}).get(system, col)
                    if (
                        link_on is not None
                        and system not in link_on
                        and col != mapped_col
                    ):
                        raise ValueError(
                            f"Conflicting output columns for code system {system!r}"
                        )
                    if avail and col not in avail:
                        raise ValueError(
                            f"codes column {col!r} (for system {system!r}) not found in "
                            f"records. Available columns: {sorted(avail, key=str)}"
                        )
                    codes_dict[system] = col
            else:
                # In list form the system key stays logical (e.g. "iso3"), while
                # columns= can rename the data column.
                for col in codes:
                    actual_col = columns.get(col, col) if columns else col
                    if avail and actual_col not in avail:
                        raise ValueError(
                            f"codes column {actual_col!r} not found in records. "
                            f"Available columns: {sorted(avail, key=str)}"
                        )
                    codes_dict[col] = actual_col
        else:
            for col in avail:
                if col in known_systems:
                    codes_dict[col] = col

        if lookup_codes is not None:
            declared = explicit_links if explicit_links is not None else columns or {}
            for system, column in lookup_codes.items():
                if (
                    avail
                    and column not in avail
                    and (link_on is None or system in declared)
                ):
                    raise ValueError(
                        f"lookup codes column {column!r} (for system {system!r}) "
                        f"not found in records. Available columns: {sorted(avail, key=str)}"
                    )

        et_is_literal = entity_type_is_literal
        if et_is_literal is None:
            et_is_literal = bool(
                entity_type is not None and avail and entity_type not in avail
            )

        resolved_attrs: list[str] | Literal["rest"] | None
        if attrs == "rest":
            resolved_attrs = "rest"
        elif attrs is not None:
            resolved_attrs = list(attrs)
        else:
            resolved_attrs = None

        schema = cls(
            id=id,
            names=name_cols,
            aliases=alias_cols,
            codes=dict(sorted(codes_dict.items())),
            attrs=resolved_attrs,
            entity_type=entity_type,
            entity_type_is_literal=et_is_literal,
            lookup_codes=(
                dict(sorted(lookup_codes.items())) if lookup_codes is not None else None
            ),
            ids_required=creates,
            names_required=creates or "name" in (link_on or ()),
            valid_from=valid_from,
            valid_until=valid_until,
        )
        schema._check_output_names(avail, link_on=link_on or [])
        return schema

    def _check_output_names(self, available: set[str], *, link_on: list[str]) -> None:
        """Refuse a code or attribute that ``to=`` could not return, by its name.

        ``attrs="rest"`` takes whatever the table holds, so it warns instead.
        """
        hidden = hidden_outputs(codes=self.codes)
        problems = [
            f"code system {system!r}: {_code_remedy(system, self.codes[system])}"
            for system in hidden
        ]
        rest = self.attrs == "rest"
        attributes = (
            available - self._assigned_columns if rest else set(self._listed_attrs)
        )
        texts = Counter(map(_as_text, attributes))
        if same := [column for column in attributes if texts[_as_text(column)] > 1]:
            raise ValueError(
                f"attribute columns {sorted(same, key=repr)!r} have the same name"
            )
        # An attribute that repeats a stored code, or the only link column, has the
        # value that to= returns. With several link columns, a row can link by another.
        codes = dict(self.codes)
        if len(link_on) == 1:
            codes = (self.lookup_codes or {}) | codes
        repeated = {name for name, column in codes.items() if name == _as_text(column)}
        repeated.difference_update(hidden_outputs(codes=repeated))
        names = texts.keys() - repeated
        # A code comes before an attribute of the same name.
        elsewhere = {
            system
            for system, column in {**(self.lookup_codes or {}), **self.codes}.items()
            if system != _as_text(column)
        }
        hidden = sorted({*hidden_outputs(attributes=names), *names & elsewhere})
        if not rest:
            problems += [
                f"attribute column {column!r}: "
                + (
                    "rename it in the data, or leave it out of the attributes"
                    if hidden_outputs(codes=[column])
                    or column in codes.keys() | elsewhere
                    else "declare it as a code"
                )
                for column in hidden
            ]
        if problems:
            raise ValueError(
                "to= would return another value for these names. " + "; ".join(problems)
            )
        if rest and hidden:
            from resolvekit._core.byod.prepare import warn_user

            warn_user(
                f"the columns {hidden!r} have the names of built-in outputs or codes, "
                "which to= returns. The columns are loaded as attributes. Rename them in "
                "the data to read them with to="
            )

    @cached_property
    def _assigned_columns(self) -> frozenset[str]:
        """Columns with another role, which ``attrs="rest"`` leaves out."""
        assigned = {"__id__", *self.names, *self.aliases, *self.codes.values()}
        if self.lookup_codes is not None:
            assigned.update(self.lookup_codes.values())
        if self.id is not None:
            assigned.add(self.id)
        if self.entity_type is not None and not self.entity_type_is_literal:
            assigned.add(self.entity_type)
        assigned.update(filter(None, (self.valid_from, self.valid_until)))
        return frozenset(assigned)

    def output_names(self, rows: Iterable[dict[str, Any]]) -> tuple[str, ...]:
        """Return the codes and attributes that *rows* add, with or without values."""
        names = {*self.codes, *self._listed_attrs}
        if self.attrs == "rest":
            names.update(set().union(*rows) - self._assigned_columns)
        return tuple(sorted(map(_as_text, names)))

    @cached_property
    def _listed_attrs(self) -> tuple[str, ...]:
        """Explicit attribute columns in output order."""
        return (
            ()
            if self.attrs == "rest"
            else tuple(sorted(self.attrs or (), key=_as_text))
        )

    @cached_property
    def _seed_column(self) -> str:
        """The ID column, or the key that ``read_records`` adds to keyed records."""
        return self.id if self.id is not None else "__id__"

    @cached_property
    def _name_columns(self) -> tuple[tuple[str, bool], ...]:
        """Name columns in order, with whether each also holds aliases."""
        return tuple((column, column in self.aliases) for column in self.names)

    @cached_property
    def _code_columns(self) -> tuple[tuple[str, str], ...]:
        return tuple(self.codes.items())

    def _attribute_columns(self, row: dict[str, Any]) -> Sequence[str]:
        if self.attrs == "rest":
            columns = row.keys() - self._assigned_columns
            try:
                return sorted(columns)
            except TypeError:  # Names of several types. Sorting by a key is slower.
                return sorted(columns, key=_as_text)
        return self._listed_attrs

    def _identity(
        self, row: dict[str, Any], faults: list[tuple[str, str]] | None
    ) -> tuple[str | None, str | None]:
        """Return the entity ID and the name that *row* gives, or None for each."""
        get = row.get
        unused: list[tuple[str, str]] = []

        seed: str | None = None
        val = get(self._seed_column)
        if type(val) is str and (text := val.strip()):
            seed = text
        elif not is_missing_record_value(val):
            seed = _stored(
                _cell_text,
                self._seed_column,
                val,
                faults if self.ids_required else unused,
            )
            seed = seed and seed.strip()

        # The first non-empty name column wins.
        canonical_name: str | None = None
        for col, holds_aliases in self._name_columns:
            val = get(col)
            if type(val) is str and val.strip():
                canonical_name = val
                break
            if holds_aliases:
                val = next(
                    (
                        value
                        for value in _cell_values(val)
                        if not is_missing_record_value(value)
                    ),
                    None,
                )
            if not is_missing_record_value(val):
                canonical_name = _stored(
                    _cell_text, col, val, faults if self.names_required else unused
                )
                break
        return seed, canonical_name

    def _period(
        self, row: dict[str, Any], faults: list[tuple[str, str]] | None
    ) -> Period | None:
        """Return the days between which *row* holds, or None if it gives neither."""
        start: date | None = None
        end: date | None = None
        if self.valid_from is not None:
            val = row.get(self.valid_from)
            if not is_missing_record_value(val):
                start = _stored(_cell_day, self.valid_from, val, faults)
        if self.valid_until is not None:
            val = row.get(self.valid_until)
            if not is_missing_record_value(val):
                read_end = partial(_cell_day, after=start)
                end = _stored(read_end, self.valid_until, val, faults)
        if start is None and end is None:
            return None
        return (
            None if start is None else start.isoformat(),
            None if end is None else end.isoformat(),
        )

    def gives_name(self, row: dict[str, Any]) -> bool:
        """Return whether *row*, which links to an entity, has a name of its own.

        The columns after the name column hold aliases and codes that stand in for
        an absent name.
        """
        return any(
            not is_missing_record_value(value)
            for column in {self.names[0], "name"}
            for value in _cell_values(row.get(column))
        )

    def row_to_record(
        self, row: dict[str, Any], *, faults: list[tuple[str, str]] | None = None
    ) -> ByodRecord:
        """Convert one raw row dict into a ``ByodRecord``.

        Empty cells (None, NaN, empty/whitespace strings) are treated as absent
        and excluded from codes, aliases, and attrs.

        Args:
            row: A single row dict from ``read_records``.
            faults: Receives the column and the fault of each value that cannot be
                stored, which the record then lacks. Without it, the first raises.

        Returns:
            A ``ByodRecord`` ready for the builder.

        Raises:
            ValueError: If a value cannot be stored and *faults* is None.
        """
        # This runs for every cell, cache hits included. In each role a non-blank
        # exact ``str`` is stored unchanged, and so is an ordinary number in attrs.
        # Every other value, subclasses included, goes through the helpers.
        get = row.get
        seed, canonical_name = self._identity(row, faults)

        # Alias columns accept a scalar or a list of aliases.
        aliases: list[str] = []
        for col in self.aliases:
            val = get(col)
            if type(val) is str and val.strip():
                aliases.append(val)
                continue
            for value in _cell_values(val):
                if type(value) is str and value.strip():
                    aliases.append(value)
                elif not is_missing_record_value(value) and (
                    (alias := _stored(_cell_text, col, value, faults)) is not None
                ):
                    aliases.append(alias)

        codes: dict[str, str] = {}
        for system, col in self._code_columns:
            val = get(col)
            if type(val) is str and val.strip():
                codes[system] = val
            elif not is_missing_record_value(val) and (
                (code := _stored(_cell_text, col, val, faults)) is not None
            ):
                codes[system] = code
        lookup_values: dict[str, str | Literal[False]] | None = None
        if self.lookup_codes is not None:
            lookup_values = {}
            for system, column in self.lookup_codes.items():
                value = get(column)
                if type(value) is str and value.strip():
                    lookup_values[system] = value
                elif not is_missing_record_value(value):
                    try:
                        if (text := coerce_lookup_input(value)) is not None:
                            lookup_values[system] = text
                    except TypeError:
                        # The linker distinguishes a malformed key from an absent key.
                        lookup_values[system] = False

        # A dataframe can have numbers for column names, which are stored as text.
        attrs: dict[str, str | int | float | bool] = {}
        for col in self._attribute_columns(row):
            val: Any = get(col)
            kind = type(val)
            if (
                (kind is str and val.strip())
                or (kind is float and math.isfinite(val))
                or kind is int
                or kind is bool
            ):
                attrs[col if type(col) is str else _as_text(col)] = val
            elif (
                not is_missing_record_value(val)
                and (value := _stored(_attribute_value, col, val, faults)) is not None
            ):
                attrs[_as_text(col)] = value

        entity_type: str | None = None
        if self.entity_type is not None:
            if self.entity_type_is_literal:
                entity_type = self.entity_type
            else:
                val = get(self.entity_type)
                if type(val) is str and val.strip():
                    entity_type = val
                elif not is_missing_record_value(val):
                    entity_type = _stored(_cell_text, self.entity_type, val, faults)

        return ByodRecord(
            entity_id_seed=seed,
            canonical_name=canonical_name,
            aliases=aliases,
            codes=codes,
            attrs=attrs,
            entity_type=entity_type,
            lookup_codes=lookup_values,
            period=self._period(row, faults),
        )


def normalize_records(
    rows: list[dict[str, Any]], schema: RecordSchema, *, all_new: bool = False
) -> list[ByodRecord]:
    """Convert rows to records, and report every row that cannot be used.

    Args:
        rows: Row dicts from ``read_records``.
        schema: Column roles of the table.
        all_new: Each row creates an entity, so it needs a name and an ID of
            its own.

    Raises:
        RecordsError: If a row holds a value that cannot be stored, or breaks a
            rule of ``all_new``.
    """
    records: list[ByodRecord] = []
    problems: list[RecordProblem] = []
    first_rows: dict[str, int] = {}
    for index, row in enumerate(rows):
        faults: list[tuple[str, str]] = []
        record = schema.row_to_record(row, faults=faults)
        usable = not faults
        if faults:
            problems.extend(
                RecordProblem(index, column, "invalid_value", message)
                for column, message in faults
            )
        if usable:
            records.append(record)
        if not all_new:
            continue
        seed = record.entity_id_seed
        if record.canonical_name is None and not any(
            column in schema.names for column, _ in faults
        ):
            problems.append(_empty_name(index, schema.names))
            usable = False
        if seed is None:
            continue
        if (first := first_rows.get(seed)) is not None:
            problems.append(
                RecordProblem(
                    index,
                    schema.id,
                    "repeated_id",
                    f"ID {seed!r} is already used by record {first}",
                    same_as=first,
                )
            )
        elif usable:
            # Without the reported records, the others make a table that loads.
            first_rows[seed] = index
    if problems:
        raise RecordsError(problems)
    return records


def _empty_name(row: int, columns: list[str]) -> RecordProblem:
    if len(columns) == 1:
        message = f"name column {columns[0]!r} is empty"
        return RecordProblem(row, columns[0], "empty_name", message)
    return RecordProblem(
        row, None, "empty_name", f"name columns {columns!r} are all empty"
    )
