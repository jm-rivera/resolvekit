"""Every record that cannot be used is reported in one error."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from resolvekit import Resolver
from resolvekit.errors import RecordsError
from resolvekit.specs import RecordSource


def _found(error: RecordsError) -> list[tuple[int, str | None, str]]:
    return [(p.row, p.column, p.code) for p in error.problems]


def test_from_records_reports_every_problem() -> None:
    rows = [
        {"id": 1, "label": "Aster", "size": 1, "tags": "a"},
        {"id": 2, "label": " ", "size": 2, "tags": "b"},
        {"id": 3, "label": "Birch", "size": float("inf"), "tags": ["c"]},
        {"id": "1", "label": "Cedar", "size": 4, "tags": "d"},
        {"id": 3, "label": "", "size": 5, "tags": "e"},
        *({"id": n, "label": ""} for n in range(4, 24)),
    ]
    with pytest.raises(RecordsError) as caught:
        Resolver.from_records(
            rows, name="label", id="id", attrs=["size", "tags", "size"], cache=False
        )
    assert _found(caught.value) == [
        (1, "label", "empty_name"),
        (2, "size", "invalid_value"),
        (2, "tags", "invalid_value"),
        (3, "id", "repeated_id"),
        (4, "label", "empty_name"),
        *((row, "label", "empty_name") for row in range(5, 25)),
    ]


def test_dates_that_give_no_period_are_reported() -> None:
    cells = [
        ("2019", None),
        (2019, None),
        (None, "2019-06"),
        ("soon", "2019-01-01"),
        ("2019-01-02", "2019-01-01"),
        ("2019-01-01", "2019-01-01"),
        (pd.Timestamp(np.datetime64("20000-01-01", "s")), None),
        ("2019-01-01T12:00", "2019-01-02"),
        (" 2019-01-01 ", None),
        ("31/01/2019", None),
    ]
    rows = [{"label": f"Firm {a}{b}", "from": a, "to": b} for a, b in cells]
    with pytest.raises(RecordsError) as caught:
        Resolver.from_records(
            rows, name="label", valid_from="from", valid_until="to", cache=False
        )
    columns = ["from", "from", "to", "from", "to", "to", "from"]
    assert _found(caught.value) == [
        *((row, column, "invalid_value") for row, column in enumerate(columns)),
        (9, "from", "invalid_value"),
    ]
    said = {problem.row: problem.message for problem in caught.value.problems}
    assert "'2019-01-01'" in said[1]
    assert "dayfirst=True" in said[9]
    with pytest.raises(ValueError, match="until"):
        Resolver.from_records(rows, name="label", valid_until="until", cache=False)


def test_the_message_counts_each_kind_of_problem() -> None:
    rows = [
        *({"id": 1, "label": "Aster"} for _ in range(12)),
        {"id": 2, "label": None},
        *({"id": n, "label": "Birch", "size": [n]} for n in range(3, 6)),
    ]
    with pytest.raises(RecordsError) as caught:
        Resolver.from_records(rows, name="label", id="id", attrs=["size"], cache=False)
    header, *kinds = str(caught.value).splitlines()
    assert "15 problems" in header
    assert [kind.split()[0] for kind in kinds] == ["11", "3", "record"]
    assert "1 (same as 0), 2 (same as 0)" in kinds[0]
    assert "'size': records 13, 14, 15" in kinds[1]
    assert "got list" in kinds[1]
    assert "record 12" in kinds[2]


def test_the_message_names_every_kind_of_problem() -> None:
    wide = {f"c{n}": [n] for n in range(12)}
    rows = [{"id": 1, "label": "Aster", **wide}, {"id": 2, "label": None}]
    with pytest.raises(RecordsError) as caught:
        Resolver.from_records(rows, name="label", id="id", attrs="rest", cache=False)
    assert "empty name" in str(caught.value)


def test_the_records_that_are_not_reported_make_a_table() -> None:
    rows = [
        {"id": 1, "label": None},
        {"id": 1, "label": "Aster"},
        {"id": 1, "label": "Birch"},
        {"id": 2, "label": "Cedar", "size": [1]},
        {"id": 2, "label": "Cedar", "size": 1},
    ]
    options = {"name": "label", "id": "id", "attrs": ["size"], "cache": False}
    with pytest.raises(RecordsError) as caught:
        Resolver.from_records(rows, **options)
    assert [(p.row, p.code, p.same_as) for p in caught.value.problems] == [
        (0, "empty_name", None),
        (2, "repeated_id", 1),
        (3, "invalid_value", None),
    ]
    reported = {p.row for p in caught.value.problems}
    kept = [row for index, row in enumerate(rows) if index not in reported]
    with Resolver.from_records(kept, **options) as own:
        assert own.resolve("Aster", to="name") == "Aster"


def test_a_csv_row_with_more_cells_than_the_header_is_reported(
    base: Resolver, tmp_path: Path
) -> None:
    path = tmp_path / "firms.csv"
    path.write_text("label,city\nAster,Bonn,\nBirch, Ltd,Lyon\nCedar\nElm,Kyiv,,x\n")
    recipe = {"sources": [RecordSource("firms", name="label", cache=False)]}
    for load in (
        lambda: base.augment(
            path, link_on=["name"], columns={"name": "label"}, cache=False
        ),
        lambda: Resolver.from_records(path, name="label", attrs="rest", cache=False),
        lambda: Resolver.from_records(path, name="label", attrs=["city"], cache=False),
        lambda: Resolver.from_spec(recipe, inputs={"firms": path}),
    ):
        with pytest.raises(RecordsError) as caught:
            load()
        assert _found(caught.value) == [
            (1, None, "invalid_value"),
            (3, None, "invalid_value"),
        ]
    assert caught.value.table == "firms"
    path.write_text('label,city\nAster,Bonn,\n"Birch, Ltd",Lyon\nCedar\n')
    with Resolver.from_records(path, name="label", attrs="rest", cache=False) as own:
        assert own.bulk(values=["Aster", "Birch, Ltd"], to="city") == ["Bonn", "Lyon"]
    path.write_text("")
    with Resolver.from_records(path, name="label", cache=False) as empty:
        assert empty.resolve("Aster", to="name") is None


@pytest.mark.parametrize("separator", [";", "\t"])
def test_a_csv_file_can_have_another_separator(
    base: Resolver, tmp_path: Path, separator: str
) -> None:
    path = tmp_path / "firms.csv"
    # The comma in the header does not make it a file with commas.
    path.write_text(
        f'label{separator}"city, main"\n"Aster, Ltd"{separator}Bonn\n',
        encoding="utf-8",
    )
    recipe = {"sources": [RecordSource("firms", name="label", cache=False)]}
    options = {"columns": {"name": "label"}, "on_miss": "mint", "cache": False}
    for load in (
        lambda: base.augment(path, link_on=["name"], **options),
        lambda: Resolver.from_records(path, name="label", cache=False),
        lambda: Resolver.from_spec(recipe, inputs={"firms": path}),
    ):
        with load() as own:
            assert own.resolve("Aster, Ltd", to="name") == "Aster, Ltd"


@pytest.mark.parametrize(
    ("options", "named"),
    [
        ({"add_aliases": "aka"}, True),
        ({"add_codes": {"ref": "aka"}}, True),
        ({"add_codes": ["aka"]}, True),
        # Nothing names the row, so it is left out.
        ({"add_attrs": ["aka"]}, False),
    ],
)
@pytest.mark.filterwarnings("ignore::resolvekit.ResolvekitWarning")
def test_any_column_that_the_call_names_finds_the_separator(
    base: Resolver, tmp_path: Path, options: dict[str, Any], named: bool
) -> None:
    path = tmp_path / "firms.csv"
    path.write_text("aka;city\nQuince;Bonn\n")
    with base.augment(
        path, link_on=["name"], on_miss="mint", cache=False, **options
    ) as own:
        assert own.resolve("Quince").is_resolved is named


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("firms.csv", "label\nCôte\n"),
        ("firms.json", '[{"label": "Côte"}]'),
        ("firms.jsonl", '{"label": "Côte"}\n'),
    ],
)
def test_a_file_that_is_not_utf_8_is_named(
    tmp_path: Path, name: str, text: str
) -> None:
    path = tmp_path / name
    path.write_text(text, encoding="cp1252")
    with pytest.raises(ValueError, match=name) as caught:
        Resolver.from_records(path, name="label", cache=False)
    assert not isinstance(caught.value, UnicodeError)


@pytest.mark.parametrize(
    ("name", "text", "said"),
    [
        pytest.param(
            "firms.csv",
            'label,city\nAster,Bonn\n"Birch,Lyon\nCedar,Kyiv\n',
            "line 3",
            id="open quote",
        ),
        pytest.param(
            "firms.csv",
            'label,city\nAster,Bonn\n\n"Birch" Ltd,Lyon\n',
            "line 4",
            id="quote inside a value",
        ),
        pytest.param(
            "firms.csv", "label,label\nAster,Birch\n", "label", id="repeated column"
        ),
        pytest.param(
            "firms.json",
            '{"a": {"label": "Aster"}, "a": {"label": "Birch"}}',
            "'a'",
            id="repeated record",
        ),
        pytest.param(
            "firms.jsonl",
            '{"label": "Aster"}\n{"label": "Birch", "label": "Cedar"}\n',
            "line 2.*'label'",
            id="repeated field",
        ),
    ],
)
def test_a_file_that_can_be_misread_is_refused(
    tmp_path: Path, name: str, text: str, said: str
) -> None:
    path = tmp_path / name
    path.write_text(text)
    with pytest.raises(ValueError, match=rf"{name}.*{said}"):
        Resolver.from_records(path, name="label", cache=False)


@pytest.mark.parametrize(
    "data",
    [[{"label": "Aster"}, None, "Birch"], {"a": {"label": "Aster"}, "b": None, "c": 5}],
)
def test_rows_that_are_not_records_are_reported(base: Resolver, data: Any) -> None:
    recipe = {"sources": [RecordSource("firms", name="label", id="id", cache=False)]}
    for load in (
        lambda: base.augment(data, link_on=["name"], columns={"name": "label"}),
        lambda: Resolver.from_records(data, name="label", cache=False),
        lambda: Resolver.from_spec(recipe, inputs={"firms": data}),
    ):
        with pytest.raises(RecordsError) as caught:
            load()
        assert _found(caught.value) == [
            (1, None, "invalid_value"),
            (2, None, "invalid_value"),
        ]


def test_an_unreadable_id_keeps_its_row() -> None:
    # Python does not turn an integer this long into text.
    rows = [
        {"id": 10**5000, "label": "Aster"},
        {"id": 2, "label": ""},
        {"id": 10**5000, "label": "Birch", "size": [1]},
    ]
    with pytest.raises(RecordsError) as caught:
        Resolver.from_records(rows, name="label", id="id", attrs=["size"], cache=False)
    assert _found(caught.value) == [
        (0, "id", "invalid_value"),
        (1, "label", "empty_name"),
        (2, "id", "invalid_value"),
        (2, "size", "invalid_value"),
    ]


@pytest.fixture
def base():
    rows = [
        {"id": "a", "label": "Aster", "sku": "S1"},
        {"id": "b", "label": "Birch", "sku": "S2"},
        {"id": "c", "label": "Birch", "sku": "S3"},
    ]
    with Resolver.from_records(
        rows, name="label", id="id", codes=["sku"], cache=False
    ) as resolver:
        yield resolver


def test_augment_reports_every_record_without_one_match(base: Resolver) -> None:
    rows = [{"name": "Aster"}, {"name": "Birch"}, {"name": "Cedar"}, {"name": None}]
    with pytest.raises(RecordsError) as caught:
        base.augment(rows, link_on=["name"], on_miss="error", cache=False)
    assert _found(caught.value) == [
        (1, None, "ambiguous"),
        (2, None, "not_found"),
        (3, None, "invalid_key"),
    ]


def test_augment_ignores_a_name_that_it_does_not_need(base: Resolver) -> None:
    rows = [
        {"sku": "S1", "name": {"common": "Aster"}, "unit": "U1"},
        {"sku": ["S2"], "unit": "U2"},
    ]
    with base.augment(rows, link_on=["sku"], add_codes=["unit"], cache=False) as grown:
        assert grown.resolve("Aster", to="unit") == "U1"
    with pytest.raises(RecordsError) as caught:
        base.augment(rows[:1], link_on=["name"], cache=False)
    assert _found(caught.value) == [(0, "name", "invalid_value")]
    keyed = {("a", 1): {"sku": "S1", "unit": "U1"}}
    with base.augment(keyed, link_on=["sku"], add_codes=["unit"], cache=False) as grown:
        assert grown.resolve("Aster", to="unit") == "U1"


def test_augment_reports_a_new_entity_whose_name_or_id_cannot_be_stored(
    base: Resolver,
) -> None:
    rows = [
        {"sku": "S8", "name": {"common": "Cedar"}, "key": "a"},
        {"sku": "S9", "name": "Elder", "key": {"a": 1}},
    ]
    with pytest.raises(RecordsError) as caught:
        base.augment(
            rows, link_on=["sku"], columns={"id": "key"}, on_miss="mint", cache=False
        )
    assert _found(caught.value) == [
        (0, "name", "invalid_value"),
        (1, "key", "invalid_value"),
    ]


def test_augment_reports_every_new_record_with_the_id_of_another(
    base: Resolver,
) -> None:
    rows = [
        {"sku": "S8", "name": "Cedar", "key": "a"},
        {"sku": "S9", "name": "Dogwood", "key": "d"},
        {"sku": "S7", "name": "Elder", "key": "b"},
    ]
    with pytest.raises(RecordsError) as caught:
        base.augment(
            rows, link_on=["sku"], columns={"id": "key"}, on_miss="mint", cache=False
        )
    assert _found(caught.value) == [(0, None, "id_in_use"), (2, None, "id_in_use")]


def test_augment_reports_a_new_entity_with_two_names(base: Resolver) -> None:
    rows = [
        {"sku": "S9", "name": "Cedar Marine", "key": "k", "other": "Cedar"},
        {"sku": "S9", "name": "CEDAR marine", "key": "k", "other": "Kedar"},
        {"sku": "S9", "name": "Kedar", "key": "k", "other": None},
        {"sku": "S9", "name": "Hazel", "key": "k", "other": ["Hazel"]},
        {"sku": "S9", "name": "Elm", "key": "k", "other": None},
        {"sku": "S9", "name": None, "key": "k", "other": "Elm"},
    ]
    options = {
        "link_on": ["sku"],
        "columns": {"id": "key"},
        "add_aliases": "other",
        "on_miss": "mint",
        "cache": False,
    }
    with base.augment(rows, **options) as own:
        created = own.resolve_id("Cedar Marine")
        for text in ("Cedar", "Kedar", "Hazel", "Elm"):
            assert own.resolve_id(text) == created
    # A code stands in for an absent name. pandas reads this one as a float.
    nameless = [rows[0] | {"sku": 102.0}, {"sku": 102.0, "name": "", "key": "k"}]
    with base.augment(nameless, **options | {"add_aliases": None}) as own:
        assert own.resolve_id("102", from_system="sku") == created
    # One code of a system is stored, and a code does not keep a name.
    coded = [
        {"sku": "S9", "name": "Cedar", "key": "k"},
        {"sku": "Birch Freight", "name": "Cedar", "key": "k"},
        {"sku": "S9", "name": "S9", "key": "k"},
    ]
    with pytest.raises(RecordsError) as caught:
        base.augment(coded, **options | {"add_aliases": None})
    assert [(p.row, p.code) for p in caught.value.problems] == [
        (1, "repeated_id"),
        (2, "repeated_id"),
    ]
    rows.append({"sku": "S9", "name": "Dogwood", "key": "k", "other": None})
    with pytest.raises(RecordsError) as caught:
        base.augment(rows, **options)
    [problem] = caught.value.problems
    assert (problem.row, problem.code, problem.same_as) == (6, "repeated_id", 0)


def test_augment_reports_linked_rows_that_disagree() -> None:
    rows = [
        {"sku": "S1", "unit": "kg", "price": 1, "sec:cik": "320193"},
        {"sku": "s1", "unit": "KG", "price": None, "sec:cik": "0000320193"},
        {"sku": "S1", "unit": "kg", "price": 2},
        {"sku": "S1", "unit": "lb", "price": 1},
    ]
    options: dict[str, Any] = {
        "link_on": ["sku"],
        "add_codes": ["unit", "sec:cik"],
        "add_attrs": ["price"],
        "cache": False,
    }
    with Resolver.from_records(
        [{"name": "Cedar", "sku": "S1"}], name="name", codes=["sku"], cache=False
    ) as own:
        with own.augment(rows[:2], **options) as grown:
            assert grown.entity("Cedar").attributes == {"price": 1}
        with pytest.raises(RecordsError) as caught:
            own.augment(rows, **options)
    assert [(p.row, p.code, p.same_as) for p in caught.value.problems] == [
        (2, "conflicting_values", 0),
        (3, "conflicting_values", 0),
    ]
