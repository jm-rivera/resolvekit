"""Columns that ``bulk(to=)`` and ``BulkResult.to()`` return, and their warning."""

from __future__ import annotations

import copy
import pickle
import warnings
from collections.abc import Callable, Iterator
from typing import Any

import numpy as np
import pandas as pd
import polars as pl
import pyarrow as pa
import pytest

import resolvekit as rk
import resolvekit.pandas
import resolvekit.polars
from resolvekit import Resolver
from resolvekit.capabilities import Corrections, DefaultMatching, Reject
from resolvekit.errors import (
    AmbiguousResolutionError,
    OutputMissingError,
    ResolutionError,
    ResolvekitWarning,
    ResolverClosedError,
)
from resolvekit.specs import Column

BIRDS = [
    {"id": "finch", "name": "Copper Finch", "code": "CF", "size": 1},
    {"id": "wren", "name": "Indigo Wren", "code": None, "size": 2},
    {"id": "twin1", "name": "Twin", "code": "T1", "size": 3},
    {"id": "twin2", "name": "Twin", "code": "T2", "size": 4},
]
# A match, a match without a code, a tie, no match, three empty inputs, an ignored one.
ROWS = ["Copper Finch", "Indigo Wren", "Twin", "zzqq", None, "", " ", "skip", "zzqq"]
IGNORED = Corrections({"skip": Reject()})
SHAPES: dict[str, Callable[[list[Any]], Any]] = {
    "list": list,
    "tuple": tuple,
    "dict": lambda rows: dict(enumerate(rows)),
    "numpy": lambda rows: np.array(rows, dtype=object),
    "pandas": lambda rows: pd.Series(rows, name="q", index=range(5, 5 + len(rows))),
    "polars": lambda rows: pl.Series("q", rows),
}


@pytest.fixture(scope="module")
def birds() -> Iterator[Resolver]:
    with Resolver.from_records(
        BIRDS,
        name="name",
        id="id",
        codes=["code"],
        attrs=["size"],
        cache=False,
        capabilities=[DefaultMatching(), IGNORED],
    ) as resolver:
        yield resolver


def _message(caught: Any) -> str:
    [warning] = caught
    assert warning.category is ResolvekitWarning
    assert warning.filename == __file__
    return str(warning.message)


def _cells(column: Any) -> list[Any]:
    if isinstance(column, dict):
        return list(column.values())
    if isinstance(column, pd.Series):
        return column.astype(object).where(column.notna(), None).tolist()
    return column.tolist() if isinstance(column, np.ndarray) else list(column)


def test_one_warning_counts_the_rows_of_each_cause(birds: Resolver) -> None:
    rows = [*ROWS, True, "Coper Finch"]
    with pytest.warns(ResolvekitWarning) as caught:
        column = birds.bulk(values=rows, to="code", on_error="warn")
    assert column == ["CF", *[None] * 9, "CF"]
    lines = _message(caught).splitlines()
    for text, count in (
        ("'zzqq'", "2 rows"),
        ("'Twin'", "1 row"),
        ("'Indigo Wren'", "1 row"),
        ("invalid_input_type", "1 row"),
        ("'Coper Finch' read as Copper Finch", "1 row"),
    ):
        [line] = [line for line in lines if text in line]
        assert line.strip().startswith(count)
    for policy in ("on_no_match", "on_ambiguous", "on_no_value", "on_error"):
        assert f'{policy}="null"' in lines[-1]
    assert "bulk() without to=" in lines[-1]


def test_a_warning_names_each_reading_of_a_text() -> None:
    values = ["Congoo", "Congoo"]
    context = {"country": pd.Series(["CD", "CG"])}
    with Resolver.lite() as resolver:
        for target, names in (
            ("iso3", "'Congoo' read as {}"),
            ("oecd:provider", "'Congoo' ({})"),
        ):
            with pytest.warns(ResolvekitWarning) as caught:
                resolver.bulk(values=values, to=target, context=context)
            message = _message(caught)
            for name in ("Democratic Republic of the Congo", "Republic of the Congo"):
                assert names.format(name) in message

    kinds = ["a", "b", "c", "d", "e"]
    rows = [{"name": "Twin", "id": kind, "kind": kind} for kind in kinds]
    # The first two rows differ only in a candidate that the warning does not list.
    types = [kinds[:4], [*kinds[:3], "e"], kinds[3:]]
    with (
        Resolver.from_records(
            rows, name="name", id="id", entity_type=Column("kind"), cache=False
        ) as resolver,
        pytest.warns(ResolvekitWarning) as caught,
    ):
        context = {"entity_types": pd.Series(types)}
        resolver.bulk(values=["Twin"] * 3, to="name", context=context)
    [line] = [line for line in _message(caught).splitlines() if " ambiguous:" in line]
    assert line.count("'Twin'") == 2
    assert "'Twin' (custom/d or custom/e)" in line


def test_the_warning_counts_values_read_as_codes(birds: Resolver) -> None:
    def notes(
        values: list[Any], resolver: Resolver = birds, **options: Any
    ) -> list[str]:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            resolver.bulk(values, to="name", **options)
        lines = [line for one in caught for line in str(one.message).splitlines()]
        return [line.strip() for line in lines if "read as a code" in line]

    assert notes(["CF", "T1", "CF", "Indigo Wren"]) == [
        "3 rows read as a code: 'CF' read as Copper Finch; 'T1' read as Twin."
    ]
    # The column may hold words that look like codes.
    assert notes(["CF", "zzqq"])
    assert not notes(["CF", "T1", None])
    assert not notes(["CF", "Indigo Wren"], from_system="code")
    assert not notes([" Custom/Finch ", "Indigo Wren"])
    with Resolver.auto() as every:
        # The code of UNICEF is also its name.
        assert not notes(["UNICEF", "Kenya"], every)
    corrections = Corrections({"finch": "custom/finch"})
    with birds.variant(capabilities=[*birds.capabilities, corrections]) as corrected:
        assert not notes(["finch", "Indigo Wren"], corrected)
    records = [{"name": "Lathe", "no": "12"}, {"name": "Press", "no": "36"}]
    with Resolver.from_records(records, name="name", codes=["no"]) as machines:
        assert notes([12, 36], machines) == [
            "2 rows read as a code: '12' read as Lathe; '36' read as Press."
        ]


def test_the_warning_says_that_numbers_need_a_system() -> None:
    with Resolver.lite() as places:
        with pytest.warns(ResolvekitWarning) as caught:
            assert places.bulk([12, "France"], to="iso3") == [None, "FRA"]
        assert 'their system as from_system=, such as "iso_numeric"' in _message(caught)
        with pytest.warns(ResolvekitWarning) as caught:
            places.bulk([999], to="iso3", from_system="iso_numeric")
        assert "from_system" not in _message(caught)


def test_an_accepted_cause_is_not_counted(birds: Resolver) -> None:
    accepted = {
        "on_no_match": "'zzqq'",
        "on_ambiguous": "'Twin'",
        "on_no_value": "'Indigo Wren'",
    }
    for policy, text in accepted.items():
        with pytest.warns(ResolvekitWarning) as caught:
            birds.bulk(values=ROWS, to="code", **{policy: "null"})
        message = _message(caught)
        assert text not in message
        assert policy not in message
        assert all(other in message for other in {*accepted.values()} - {text})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        birds.bulk(values=ROWS, to="code", **dict.fromkeys(accepted, "null"))
        birds.bulk(values=[None, "", "skip"], to="code")
        birds.bulk(values=[], to="code")
        birds.bulk(values=[*ROWS, "Coper Finch", True], on_error="warn")


def test_every_surface_warns_at_the_line_of_the_caller(birds: Resolver) -> None:
    frame = pl.DataFrame({"q": ["zzqq", "Copper Finch"]})
    texts = frame["q"].to_list()
    series = pd.Series(texts)
    expression = pl.col("q").resolvekit
    calls: list[Callable[[], Any]] = [
        lambda: birds.bulk(values=texts, to="code"),
        lambda: birds.to("code").bulk(values=texts),
        lambda: rk.bulk(values=texts, to="code"),
        lambda: rk.to("code").bulk(values=texts),
        lambda: series.resolvekit.resolve(to="code"),
        lambda: frame.select(expression.resolve(to="code"))["q"],
    ]
    with rk.override(birds):
        for call in calls:
            with pytest.warns(ResolvekitWarning) as caught:
                assert _cells(call()) == [None, "CF"]
            assert "1 row without a match: 'zzqq'" in _message(caught)


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("target", ["code", ["code", "size"], "size"])
def test_a_result_gives_the_column_that_bulk_gives(
    birds: Resolver, shape: str, target: Any
) -> None:
    accept = {"on_no_match": "null", "on_ambiguous": "best"}
    for rows in (ROWS, []):
        values = SHAPES[shape](rows)
        for options in ({}, {"fill_value": "?"}):
            direct = birds.bulk(
                values=values,
                to=target,
                on_no_value="null",
                **accept,
                **options,
            )
            result = birds.bulk(values=values, **accept)
            column = result.to(target, on_no_value="null", **options)
            assert type(column) is type(direct)
            assert _cells(column) == _cells(direct)
            if shape in ("pandas", "polars"):
                assert column.dtype == direct.dtype
                assert column.name == "q"
            if shape == "pandas":
                assert column.index.equals(values.index)
            if shape == "dict":
                assert column.keys() == values.keys()
    if target == "code":
        assert _cells(birds.bulk(values=["Twin"], **accept).to("code")) == ["T1"]


def test_a_result_warns_only_about_matches_without_the_output(
    birds: Resolver,
) -> None:
    result = birds.bulk(values=ROWS)
    with pytest.warns(ResolvekitWarning) as caught:
        assert result.to("code") == ["CF", *[None] * 8]
    message = _message(caught)
    assert "1 row matched" in message
    assert "'Indigo Wren'" in message
    assert "zzqq" not in message
    assert "Twin" not in message
    with pytest.raises(OutputMissingError):
        result.to("code", on_no_value="raise")
    with pytest.raises(ValueError, match="on_no_value"):
        result.to("code", on_no_value="keep")  # type: ignore[arg-type]  # invalid
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert result.to("size")[1] == 2
        assert result.failures.to("code", fill_value="?")[:2] == ["?", "?"]


def test_a_summary_counts_the_rows_that_nobody_asked_about_apart(
    birds: Resolver,
) -> None:
    result = birds.bulk([*ROWS, "Coper Finch", True], on_error="null")
    assert result.summary()._asdict() == {
        "total": 11,
        "resolved": 3,
        "ambiguous": 1,
        "no_match": 2,
        "error": 1,
        "blank": 3,
        "ignored": 1,
        "corrected": 1,
    }
    assert [row.query_text for row in result.failures] == ["Twin", "zzqq", "zzqq", None]
    assert pickle.loads(pickle.dumps(result)).summary() == result.summary()
    # In the flat columns, a blank row is one that has no match and no text.
    rows = result.unnest()
    blank = [r["status"] == "no_match" and r["query_text"] is None for r in rows]
    assert sum(blank) == 3
    shown = repr(result)
    assert "blank=3 ignored=1 corrected=1" in shown
    assert "blank: 3 | ignored: 1 | corrected: 1" in result._repr_html_()
    assert "blank" not in repr(birds.bulk(["Copper Finch"]))
    assert "skip" not in birds.bulk(["skip", "zzqq"])._repr_html_()


def test_unnest_says_how_each_row_was_matched(birds: Resolver) -> None:
    rows = ["Copper Finch", "Coper Finch", "CF", "Twin", "Copper Sparrow", None]
    tiers = ["exact_name", "fuzzy", "exact_code", None, None, None]
    frame = birds.bulk(pl.Series(rows)).unnest()
    assert frame["match_tier"].to_list() == tiers
    corrected = [False, True, False, False, False, False]
    assert frame["is_spelling_correction"].to_list() == corrected
    records = birds.bulk(rows).unnest()
    assert [row["is_spelling_correction"] for row in records] == corrected
    # An answer of a person has the tier of a code, and a reason of its own.
    chosen = Corrections({"Twin": records[0]["entity_id"]})
    with birds.variant(capabilities=[*birds.capabilities, chosen]) as reviewed:
        detail = reviewed.bulk(["Twin", "CF", "zzqq"]).unnest()
    assert [(row["match_tier"], row["match_reason"]) for row in detail] == [
        ("exact_code", "capability_match"),
        ("exact_code", "exact_code_match"),
        (None, "no_candidates"),
    ]
    labelled = birds.bulk(pd.Series(rows)).unnest()
    assert labelled["match_tier"].isna().tolist() == [tier is None for tier in tiers]
    assert labelled[labelled["is_spelling_correction"]].index.tolist() == [1]
    # The entity that "best" chose, with the status of the lookup.
    settled = birds.bulk(pd.Series(["Twin", "zzqq"]), on_ambiguous="best")
    best, nothing = settled.unnest().to_dict("records")
    assert best["entity_id"] == settled.to_list()[0].entity_id
    assert (best["status"], best["match_tier"]) == ("ambiguous", "exact_name")
    assert best["score"] > 0
    assert pd.isna(nothing["entity_id"])


def test_the_warning_names_the_column(birds: Resolver) -> None:
    label = "to='code' of column 'q' gives"
    texts = ["zzqq", "Copper Finch"]
    pandas, polars = pd.Series(texts, name="q"), pl.Series("q", texts)
    frame = polars.to_frame()
    name = pl.col("q")
    expressions = [
        name.resolvekit.resolve("code", resolver=birds),
        name.resolvekit.resolve("code", resolver=birds).alias("other"),
    ]
    calls: list[Callable[[], Any]] = [
        lambda: birds.bulk(pandas, to="code"),
        lambda: birds.bulk(polars, to="code"),
        *(lambda one=one: frame.lazy().select(one).collect() for one in expressions),
    ]
    for call in calls:
        with pytest.warns(ResolvekitWarning) as caught:
            call()
        assert label in _message(caught)
    context = {"country": pl.lit("FR")}
    with pytest.warns(ResolvekitWarning, match="to='iso3' of column 'q' gives"):
        frame.select(name.resolvekit.resolve("iso3", context=context))
    renamed = name.alias("bird").resolvekit.resolve("code", resolver=birds)
    with pytest.warns(ResolvekitWarning, match="of column 'bird' gives"):
        frame.select(renamed)
    with pytest.warns(ResolvekitWarning, match="to='code' of column 'q' gives"):
        birds.bulk(pd.Series(["Indigo Wren"], name="q")).to("code")
    for unnamed in (texts, pd.Series(texts), pl.Series(texts)):
        with pytest.warns(ResolvekitWarning, match="^to='code' gives"):
            birds.bulk(unnamed, to="code")
    # pandas allows a name that cannot be compared.
    with pytest.warns(ResolvekitWarning, match="to='code' of column <NA> gives"):
        birds.bulk(pd.Series(texts, name=pd.NA), to="code")


def test_a_result_without_its_resolver_gives_no_column() -> None:
    def result() -> rk.BulkResult:
        with Resolver.from_records(BIRDS, name="name", cache=False) as resolver:
            detached = pickle.loads(pickle.dumps(resolver.bulk(values=["Twin"])))
            with pytest.raises(ResolverClosedError):
                detached.to("name")
            found = resolver.bulk(values=["Copper Finch"])
            assert copy.copy(found).to("name") == ["Copper Finch"]
            return found

    closed = result()
    with pytest.raises(ResolverClosedError):
        closed.to("name")


def test_a_result_reads_each_entity_once(birds: Resolver, monkeypatch) -> None:
    result = birds.bulk(values=["Copper Finch", "copper finch", "COPPER FINCH"] * 2)
    read = []
    lookup = birds._code_lookup
    get_entity = lookup.get_entity
    monkeypatch.setattr(
        lookup, "get_entity", lambda *key: (read.append(key), get_entity(*key))[1]
    )
    assert result.to("code") == ["CF"] * 6
    assert len(read) == 1


def test_a_fill_value_takes_the_place_of_every_missing_output(
    birds: Resolver,
) -> None:
    rows = [*ROWS, True]
    filled = ["CF", "?", "?", "?", None, None, None, None, "?", "?"]
    for policy in ("warn", "null"):
        with pytest.warns(ResolvekitWarning) as caught:
            column = birds.bulk(
                values=rows,
                to="code",
                fill_value="?",
                on_error=policy,
            )
        assert column == filled
        assert "2 rows without a match" in _message(caught)
    for policy, error in (
        ("on_no_match", ResolutionError),
        ("on_ambiguous", AmbiguousResolutionError),
        ("on_no_value", OutputMissingError),
    ):
        with (
            warnings.catch_warnings(action="ignore"),
            pytest.raises(error),
        ):
            birds.bulk(values=ROWS, to="code", fill_value="?", **{policy: "raise"})


def test_options_of_the_output_need_an_output(birds: Resolver) -> None:
    for option in ({"fill_value": "?"}, {"on_no_value": "null"}):
        with pytest.raises(ValueError, match=r"\.to\("):
            birds.bulk(values=["Twin"], **option)


@pytest.mark.parametrize("name", ["output", "not_found", "on_missing"])
def test_removed_arguments_name_their_replacement(birds: Resolver, name: str) -> None:
    advice = {"output": "unnest", "not_found": "on_no_match", "on_missing": "on_no_val"}
    values = ["Copper Finch"]
    accessor = pd.Series(values).resolvekit
    expression = pl.col("q").resolvekit
    with rk.override(birds):
        for call in (
            lambda **old: birds.bulk(values=values, to="code", **old),
            lambda **old: birds.to("code").bulk(values=values, **old),
            lambda **old: rk.bulk(values=values, to="code", **old),
            lambda **old: accessor.resolve(to="code", **old),
            lambda **old: expression.resolve(to="code", **old),
        ):
            with pytest.raises(TypeError, match=advice[name]):
                call(**{name: "null"})


@pytest.mark.parametrize("dtype", [object, "str", "string", "category"])
def test_the_type_of_a_pandas_column_does_not_depend_on_its_values(
    birds: Resolver, dtype: Any
) -> None:
    outputs = {
        "code": "code",
        "chain": ["code", "size"],
        "name": "name",
        "id": "entity_id",
        "tier": "match_tier",
        "score": "score",
    }

    def schemas(rows: list[str | None]) -> tuple[pa.Schema, pa.Schema]:
        column = pd.Series(rows, dtype=dtype)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            added = pd.DataFrame({"q": column}).resolvekit.add_columns("q", outputs)
        assert birds.bulk(column).to("code").dtype == added["code"].dtype
        frames = added.drop(columns="q"), birds.bulk(column).unnest()
        return tuple(
            pa.Schema.from_pandas(frame, preserve_index=False).remove_metadata()
            for frame in frames
        )

    with rk.override(birds):
        expected = schemas(["Copper Finch", "zzqq"])
        assert "null" not in {str(kind) for schema in expected for kind in schema.types}
        for rows in (["zzqq"], [None, ""], []):
            assert schemas(rows) == expected

    # An attribute and a kept input can be anything.
    assert birds.bulk(pd.Series(["zzqq"]), to="size", on_no_match="null").dtype == "O"
    kept = birds.bulk(
        pd.Series(["Copper Finch", True], dtype=object), to="code", on_error="keep"
    )
    assert kept.tolist() == ["CF", True]


def test_a_polars_column_has_the_type_of_its_values(birds: Resolver, tmp_path) -> None:
    known, lacking, unknown = "Copper Finch", "Indigo Wren", "zzqq"
    quiet = {"on_no_match": "null", "on_no_value": "null", "on_error": "keep"}
    for rows, target, dtype in (
        ([known, lacking, unknown], "code", pl.String),
        ([lacking, unknown], "code", pl.String),
        ([], "code", pl.String),
        ([known, unknown], "size", pl.Int64),
        ([known, lacking], ["code", "size"], pl.String),
    ):
        column = birds.bulk(values=pl.Series("q", rows, pl.String), to=target, **quiet)
        assert column.dtype == dtype
        if dtype == pl.String:
            path = tmp_path / "birds.parquet"
            column.to_frame().write_parquet(path)
            assert pl.read_parquet(path)["q"].to_list() == column.to_list()
    kept = birds.bulk(
        values=pl.Series("q", [known, True], dtype=pl.Object), to="code", **quiet
    )
    assert kept.dtype == pl.Object
    assert kept.to_list() == ["CF", True]


def test_a_list_in_the_context_is_one_value_for_every_row() -> None:
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        values = ["France", "Germany"]
        context = {"entity_types": ["geo.country", "geo.city"]}
        with warnings.catch_warnings(action="ignore"):  # No module has cities.
            assert resolver.bulk(values=values, context=context, to="iso3") == [
                resolver.resolve(value, context=context, to="iso3") for value in values
            ]
            expression = pl.col("q").resolvekit
            frame = pl.DataFrame({"q": values})
            with rk.override(resolver):
                column = frame.select(expression.resolve(to="iso3", context=context))
            assert column["q"].to_list() == ["FRA", "DEU"]
        for context in (
            {"country": ["FR", "DE"]},
            {"as_of": ["2020-01-01", "2021-01-01"]},
            {"entity_types": [["geo.country"], ["geo.country"]]},
        ):
            with pytest.raises(ValueError, match="Series"):
                resolver.bulk(values=values, context=context)
            with rk.override(resolver), pytest.raises(ValueError, match="Series"):
                expression.resolve(to="iso3", context=context)


def test_bulk_numpy_rejects_inputs_that_are_not_columns():
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        for values in (np.array("France"), np.array(840), np.array([["France"]])):
            with pytest.raises(ValueError, match="one-dimensional"):
                resolver.bulk(values=values, to="iso3", on_error="keep")


def test_bulk_numpy_keeps_nested_values_in_single_cells():
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        empty = resolver.bulk(values=np.array([], dtype=object), to="aliases")
        assert empty.shape == (0,)
        values = np.array(["France", "France"])
        result = resolver.bulk(values=values, to="aliases")
        assert result.shape == values.shape
        assert result.tolist() == [resolver.resolve("France", to="aliases")] * 2


def test_unnest_has_its_columns_for_an_empty_column(birds: Resolver) -> None:
    empty = pd.Series([], dtype=str), pl.Series([], dtype=pl.String)
    full = pd.Series(["Twin"]), pl.Series(["Twin"])
    for nothing, something in zip(empty, full, strict=True):
        frame = birds.bulk(values=nothing).unnest()
        assert list(frame.columns) == list(
            birds.bulk(values=something).unnest().columns
        )
        assert len(frame) == 0
        dtypes = birds.bulk(something).unnest().dtypes
        assert list(frame.dtypes) == list(dtypes)


def test_a_character_that_cannot_be_encoded_affects_only_its_row(
    birds: Resolver,
) -> None:
    broken = "Copper\udcff Finch"
    rows = birds.bulk(values=["Copper Finch", broken, "Copper Finch"])
    assert [row.status for row in rows][::2] == ["resolved", "resolved"]
    read = "Copper\N{REPLACEMENT CHARACTER} Finch"
    assert birds.resolve(broken) == birds.resolve(read) == rows[1]
    assert birds.suggest(broken) == birds.suggest(read)
    assert birds.snap(query=broken, candidates=["Copper Finch"]) == birds.snap(
        query=read, candidates=["Copper Finch"]
    )
    for refused in (birds.related, birds.within, birds.group):
        with pytest.raises(rk.ResolutionError, match="\N{REPLACEMENT CHARACTER}"):
            refused(broken)
    inside = {"parent_ids": [broken]}
    assert rk.resolve("France", context=inside).status == "no_match"
    assert birds.diagnostics.inspect(broken).model_dump_json()


def test_failures_can_be_joined_back_to_the_column(birds: Resolver) -> None:
    values = pd.Series(["Copper Finch", "Nobody", "Nothing"], index=["x", "y", "z"])
    failures = birds.bulk(values=values).failures
    assert failures.values.index.tolist() == ["y", "z"]
    assert failures.unnest()["query_text"].to_dict() == {"y": "Nobody", "z": "Nothing"}
    rows = birds.bulk(values=pl.Series("q", values.to_list())).failures
    assert rows.unnest()["query_text"].to_list() == ["Nobody", "Nothing"]
