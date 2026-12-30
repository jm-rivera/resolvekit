"""Optional pandas and Polars ingestion for resolution cases."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, cast

from resolvekit._core.api.output_spec import UNSET
from resolvekit._core.api.query.match_policy import MinTier, TypePreference
from resolvekit._core.util.lookup_input import is_missing
from resolvekit.evals._inputs.resolution import (
    Ambiguous,
    Blocked,
    Case,
    CaseId,
    Expectation,
    InvalidInput,
    NoMatch,
    Resolved,
    validate_case_id,
    validate_pack_id,
)
from resolvekit.evals._inputs.values import Scalar

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl


def _identity(value: object) -> Resolved:
    if isinstance(value, dict) and value.keys() == {"pack_id", "entity_id"}:
        fields = cast(dict[str, object], value)
        pack, entity = fields["pack_id"], fields["entity_id"]
        if isinstance(pack, str) and isinstance(entity, str):
            return Resolved(pack_id=pack, entity_id=entity)
    raise ValueError("expected a struct with pack_id and entity_id")


def _expected(status: object, target: object, pack: str | None) -> Expectation:
    if status == "resolved":
        if pack is None:
            raise ValueError("resolved rows require pack_id or pack_column")
        if not isinstance(target, str):
            raise ValueError("resolved rows require a full canonical entity ID")
        return Resolved(pack_id=pack, entity_id=target)
    if status == "ambiguous":
        if is_missing(target) or (isinstance(target, str) and not target):
            return Ambiguous()
        tolist = getattr(target, "tolist", None)
        if callable(tolist):
            target = tolist()
        if not isinstance(target, (list, tuple)):
            raise ValueError(
                "an ambiguous target must be a list of qualified identities"
            )
        return Ambiguous(includes=map(_identity, target))
    if status in ("no_match", "invalid_input", "blocked"):
        if not is_missing(target) and not (isinstance(target, str) and not target):
            raise ValueError(f"{status} rows require an empty target")
        if status == "invalid_input":
            return InvalidInput()
        return Blocked() if status == "blocked" else NoMatch()
    raise ValueError(
        "status must be resolved, ambiguous, no_match, invalid_input or blocked"
    )


def _rows(
    frame: pd.DataFrame | pl.DataFrame, columns: tuple[str, ...]
) -> Iterator[tuple[object, ...]]:
    import sys

    pandas_module = sys.modules.get("pandas")
    polars_module = sys.modules.get("polars")
    if polars_module is not None and isinstance(frame, polars_module.LazyFrame):
        raise TypeError("pass an eager label frame; call collect() on the LazyFrame")
    pandas_frame = pandas_module is not None and isinstance(
        frame, pandas_module.DataFrame
    )
    polars_frame = polars_module is not None and isinstance(
        frame, polars_module.DataFrame
    )
    if not (pandas_frame or polars_frame):
        raise TypeError("labels must be an eager pandas or Polars DataFrame")
    if missing := set(columns).difference(frame.columns):
        raise ValueError(f"missing label columns: {', '.join(sorted(missing))}")
    if pandas_frame:
        pandas_frame = cast("pd.DataFrame", frame)
        if not pandas_frame.columns.is_unique:
            raise ValueError("label frame contains duplicate column names")
        selected = pandas_frame.loc[:, list(columns)]
        for name, column in selected.items():
            # pandas 3 stores a missing string as NaN. Polars and
            # object columns give None, so match them. Float NaN stays.
            if isinstance(column.dtype, pandas_module.StringDtype):
                selected[name] = column.astype(object).where(column.notna(), None)
        yield from selected.itertuples(index=False, name=None)
    else:
        yield from cast("pl.DataFrame", frame).select(*columns).iter_rows()


def to_pandas(records: list[dict[str, object]]) -> pd.DataFrame:
    import pandas as pd

    frame = pd.DataFrame.from_records(records)
    for name in ("input", "case_id"):
        if name in frame:
            frame[name] = pd.Series([record[name] for record in records], dtype=object)
    return frame


def to_polars(records: list[dict[str, object]]) -> pl.DataFrame:
    import polars as pl

    return pl.DataFrame(
        records,
        schema_overrides={
            name: pl.Object
            for name in (records[0] if records else {})
            if name in {"case_id", "input"} or name.endswith("_context")
        },
        infer_schema_length=None,
    )


def _preferred(value: object) -> TypePreference:
    # pandas can hold a list cell as a NumPy array.
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        value = tolist()
    return UNSET if is_missing(value) else cast("str | list[str]", value)


def cases_from_dataframe(
    frame: pd.DataFrame | pl.DataFrame,
    *,
    id: str,
    input: str,
    expected: str,
    status: str | None = None,
    pack_id: str | None = None,
    pack_column: str | None = None,
    context: Mapping[str, str] | None = None,
    from_system: str | None = None,
    min_tier: str | None = None,
    prefer_types: str | None = None,
    tags: Sequence[str] = (),
) -> Iterator[Case]:
    if pack_id is not None:
        if pack_column is not None:
            raise ValueError("choose either pack_id or pack_column")
        validate_pack_id(pack_id)
    context = context or {}
    columns = tuple(
        dict.fromkeys(
            [
                id,
                input,
                expected,
                *context.values(),
                *tags,
                *(
                    col
                    for col in (
                        status,
                        pack_column,
                        from_system,
                        min_tier,
                        prefer_types,
                    )
                    if col is not None
                ),
            ]
        )
    )
    for index, values in enumerate(_rows(frame, columns), start=1):
        row = dict(zip(columns, values, strict=True))
        try:
            case_id = row[id]
            validate_case_id(case_id)
            pack = pack_id if pack_column is None else row[pack_column]
            if pack_column is not None:
                validate_pack_id(pack)
            call_context = {
                key: row[col]
                for key, col in context.items()
                if not is_missing(row[col])
            }
            raw_input = row[input]
            # Only None and a float NaN can be saved with a case.
            if is_missing(raw_input) and not isinstance(raw_input, float):
                raw_input = None
            raw_status = row[status] if status is not None else "resolved"
            system = row[from_system] if from_system is not None else None
            tier = row[min_tier] if min_tier is not None else None
            preferred = row[prefer_types] if prefer_types is not None else UNSET
            yield Case(
                raw_input,
                id=cast(CaseId, case_id),
                expected=_expected(
                    raw_status if not is_missing(raw_status) else None,
                    row[expected],
                    cast(str | None, pack),
                ),
                context=call_context,
                from_system=None if is_missing(system) else cast(str, system),
                min_tier=None if is_missing(tier) else cast(MinTier, tier),
                prefer_types=_preferred(preferred),
                tags={
                    tag: None if is_missing(row[tag]) else cast(Scalar, row[tag])
                    for tag in tags
                },
            )
        except (ValueError, TypeError) as exc:
            raise ValueError(f"invalid label row {index}: {exc}") from exc
