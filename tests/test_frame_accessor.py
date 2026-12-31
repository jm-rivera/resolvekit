"""Tests for ``add_columns()`` on pandas and Polars DataFrames."""

from __future__ import annotations

import inspect
import warnings
from typing import Any

import numpy as np
import pandas as pd
import polars as pl
import pytest

import resolvekit as rk
import resolvekit.pandas
import resolvekit.polars
from resolvekit.errors import UnknownOutputError

_COUNTRIES = ["France", "Congo", "Frnace", "Atlantis", "World"]


@pytest.fixture(params=["pandas", "polars"])
def frame(request: pytest.FixtureRequest) -> Any:
    columns = {"country": _COUNTRIES, "value": [1, 2, 3, 4, 5]}
    if request.param == "pandas":
        return pd.DataFrame(columns, index=[7, 7, 8, 9, 10])
    return pl.DataFrame(columns)


def test_several_outputs_match_bulk_and_share_one_warning(frame: Any) -> None:
    outputs = {"code": "iso3", "label": ["name:fr", "name"], "number": "numeric"}
    before = list(frame.columns)
    with pytest.warns(rk.ResolvekitWarning) as caught:
        result = frame.resolvekit.add_columns("country", outputs)

    assert list(frame.columns) == before
    assert list(result.columns) == [*before, *outputs]
    if isinstance(frame, pd.DataFrame):
        assert result.index.equals(frame.index)
    quiet: Any = dict.fromkeys(("on_no_match", "on_ambiguous", "on_no_value"), "null")
    for name, output in outputs.items():
        expected = rk.bulk(frame["country"], to=output, **quiet)
        assert list(result[name]) == list(expected)
    messages = [str(warning.message) for warning in caught]
    assert ["Atlantis" in message for message in messages] == [True, False]
    assert ["World" in message for message in messages] == [True, True]
    assert {warning.filename for warning in caught} == {__file__}


def test_a_new_column_can_have_any_name() -> None:
    frame = pd.DataFrame({0: ["Brasil"], "value": [1]})
    result = frame.resolvekit.add_columns(0, {0: "name", "self": "iso3"})
    assert result.to_dict("list") == {0: ["Brazil"], "value": [1], "self": ["BRA"]}
    result.loc[0, "value"] = 2
    assert frame.to_dict("list") == {0: ["Brasil"], "value": [1]}
    frame = pl.DataFrame({"country": ["Brasil"]})
    assert frame.resolvekit.add_columns("country", {"self": "iso3"})["self"][0] == "BRA"


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize(
    ("source", "to", "added"),
    [
        (("place", "name"), "iso3", ("iso3", "")),
        (("place", "name"), {("place", "code"): "iso3"}, ("place", "code")),
        (("place", "name", "en"), {("place", "code"): "iso3"}, ("place", "code", "")),
        (("place", "name", "en"), "iso3", ("iso3", "", "")),
        (("place",), "iso3", ("iso3",)),
    ],
)
def test_a_new_column_has_a_label_for_each_level(
    source: tuple[str, ...], to: Any, added: tuple[str, ...]
) -> None:
    frame = pd.DataFrame([["Brasil"]], columns=pd.MultiIndex.from_tuples([source]))
    result = frame.resolvekit.add_columns(source, to)
    assert result.columns.tolist() == [source, added]
    assert result[added].tolist() == ["BRA"]


@pytest.mark.parametrize("to", [{"iso3": "iso3"}, {("iso3",): "iso3"}, "iso3"])
def test_a_group_of_columns_is_not_overwritten(to: Any) -> None:
    labels = [("iso3", "name"), ("iso3", "value")]
    frame = pd.DataFrame([["Brasil", 1]], columns=pd.MultiIndex.from_tuples(labels))
    with pytest.raises(ValueError, match="group"):
        # The object is no resolver, so a lookup would raise another error.
        frame.resolvekit.add_columns(labels[0], to, resolver=object())
    result = frame.resolvekit.add_columns(labels[0], {labels[1]: "iso3"})
    assert result.to_numpy().tolist() == [["Brasil", "BRA"]]


class _Recorder:
    """Stands in for a resolver, and keeps the options of the call."""

    def bulk(self, values: Any, *, to: Any, **options: Any) -> Any:
        self.options = options
        return [values]


def test_every_option_reaches_the_resolver(frame: Any) -> None:
    for method, arguments in (
        (frame.resolvekit.add_columns, ("country", "iso3")),
        (frame["country"].resolvekit.resolve, ("iso3",)),
    ):
        names = set(inspect.signature(method).parameters) - {"column", "to", "resolver"}
        options = {name: object() for name in names}
        recorder = _Recorder()
        method(*arguments, resolver=recorder, **options)
        assert recorder.options == options


def test_the_name_of_an_output_does_not_replace_a_column() -> None:
    for library in (pd, pl):
        frame = library.DataFrame({"name": ["Brasil"]})
        with pytest.raises(ValueError, match="already has a column"):
            frame.resolvekit.add_columns("name", "name")
        result = frame.resolvekit.add_columns("name", {"name": "name"})
        assert list(result.columns) == ["name"]
        assert list(result["name"]) == ["Brazil"]


@pytest.mark.parametrize(
    ("to", "error"),
    [
        (["iso3", "name"], TypeError),
        ({}, ValueError),
        ({"x": "is03"}, UnknownOutputError),
    ],
)
def test_wrong_outputs_are_refused(frame: Any, to: Any, error: type[Exception]) -> None:
    with pytest.raises(error):
        frame.resolvekit.add_columns("country", to)


MATCH_OUTPUTS = ("entity_id", "status", "score", "match_tier", "is_spelling_correction")


def test_the_match_can_be_added_beside_the_outputs() -> None:
    texts = ["France", "Congo", "Frnace", "Atlantis", None]
    outputs = {"code": "iso3", **{name: name for name in MATCH_OUTPUTS}}
    expected = {
        "code": ["FRA", "COD", "FRA", "?", None],
        "entity_id": ["country/FRA", "country/COD", "country/FRA", None, None],
        "status": ["resolved", "ambiguous", "resolved", "no_match", "no_match"],
        "match_tier": ["exact_name", "exact_name", "fuzzy", None, None],
        "is_spelling_correction": [False, False, True, None, None],
    }
    options: Any = {"on_ambiguous": "best", "on_no_value": "raise", "fill_value": "?"}
    for library in (pd, pl):
        frame = library.DataFrame({"country": texts})
        with pytest.warns(rk.ResolvekitWarning) as caught:
            result = frame.resolvekit.add_columns("country", outputs, **options)
        assert len(caught) == 1
        assert "to='iso3' of column 'country' gives" in str(caught[0].message)
        assert '"status"' in str(caught[0].message)
        assert "bulk()" not in str(caught[0].message)
        for name, values in expected.items():
            column = result[name]
            if library is pd:
                column = column.astype(object).where(column.notna(), None)
            assert list(column) == values
        assert (result["score"] > 0.5).to_list()[:3] == [True] * 3
        corrected = result["is_spelling_correction"]
        rows = result[corrected] if library is pd else result.filter(corrected)
        assert list(rows["country"]) == ["Frnace"]

        # Every row has a status, so the warning names another column.
        found = {"status": "status", "id": "entity_id"}
        with pytest.warns(rk.ResolvekitWarning, match="to='entity_id' of column"):
            frame.resolvekit.add_columns("country", found)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            missing = library.DataFrame({"country": ["Atlantis"]})
            missing.resolvekit.add_columns("country", "status")
            # The columns of an empty frame keep their types.
            empty = result[:0][["country"]].resolvekit.add_columns("country", outputs)
        for name in ("score", "is_spelling_correction"):
            assert empty[name].dtype == result[name].dtype


def test_only_columns_take_the_outputs_of_the_match(frame: Any) -> None:
    for name in MATCH_OUTPUTS:
        for call in (
            lambda name=name: rk.bulk(["France"], to=name),
            lambda name=name: rk.resolve("France", to=name),
            lambda name=name: rk.bulk(["France"]).to(name),
            lambda name=name: frame.resolvekit.add_columns(
                "country", {"x": ["iso3", name]}
            ),
        ):
            with pytest.raises(UnknownOutputError) as caught:
                call()
            assert "add_columns()" in (caught.value.hint or "")
            assert ("resolve_id()" in (caught.value.hint or "")) == (
                name == "entity_id"
            )


def test_loaded_data_comes_before_the_outputs_of_the_match() -> None:
    with rk.Resolver.from_records(
        [{"name": "Desk", "status": "sold", "score": 7}],
        name="name",
        codes=["status"],
        attrs=["score"],
        cache=False,
        warm=False,
    ) as resolver:
        assert resolver.resolve("Desk", to="status") == "sold"
        for library in (pd, pl):
            result = library.DataFrame({"q": ["Desk"]}).resolvekit.add_columns(
                "q", {"status": "status", "score": "score"}, resolver=resolver
            )
            assert (result["status"][0], result["score"][0]) == ("sold", 7)


def test_a_misspelt_column_is_named_before_the_output() -> None:
    missing = (KeyError, pl.exceptions.ColumnNotFoundError)
    for library in (pd, pl):
        frame = library.DataFrame({"country": ["France"], "iso3": ["FRA"]})
        with pytest.raises(missing, match="Country"):
            frame.resolvekit.add_columns("Country", "iso3")


def test_two_columns_with_one_name_are_refused() -> None:
    frame = pd.DataFrame([["France", "Kenya"]], columns=["place", "place"])
    with pytest.raises(ValueError, match="place"):
        frame.resolvekit.add_columns("place", "iso3")


@pytest.mark.parametrize("column", [["country"], ["country", "value"], slice(0, 2)])
def test_only_one_column_can_be_resolved(frame: Any, column: Any) -> None:
    with pytest.raises(TypeError, match="column="):
        frame.resolvekit.add_columns(column, "iso3")


@pytest.mark.parametrize("library", [pd, pl])
def test_an_array_of_names_is_not_one_column(library: Any) -> None:
    frame = library.DataFrame({"country": ["France"], "value": [1]})
    with pytest.raises(TypeError, match="column="):
        frame.resolvekit.add_columns(np.array(["country", "value"]), "iso3")


def test_the_methods_of_a_column_point_to_add_columns(frame: Any) -> None:
    for name in ("resolve", "bulk"):
        with pytest.raises(AttributeError, match="add_columns"):
            getattr(frame.resolvekit, name)
    assert not hasattr(frame.resolvekit, "missing")


def test_a_given_resolver_is_used() -> None:
    with rk.Resolver.from_records(
        [{"name": "Desk", "ref": "A"}],
        name="name",
        codes=["ref"],
        entity_type="desk",
        cache=False,
        warm=False,
    ) as resolver:
        for library in (pd, pl):
            frame = library.DataFrame({"q": ["Desk"]})
            result = frame.resolvekit.add_columns("q", "ref", resolver=resolver)
            assert list(result["ref"]) == ["A"]
