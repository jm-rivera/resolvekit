"""The context on the caller's own records, alone and beside the countries."""

import csv
import warnings
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from importlib.resources import files
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl
import pytest

from resolvekit import ResolutionContext, Resolver, ResolverSpec
from resolvekit.errors import UnknownContextKeyError
from resolvekit.specs import Modules, RecordSource

_COUNTRIES = Path(str(files("resolvekit"))) / "_data" / "geo" / "countries"
_ROWS = [
    {"id": "f", "name": "Enrolment", "sex": "Female", "age": 15, "total": True},
    {"id": "m", "name": "Enrolment", "sex": "Male", "age": 1, "total": False},
    {"id": "all", "name": "Enrolment"},
]


@pytest.fixture(scope="module")
def own() -> Iterator[Resolver]:
    with Resolver.from_records(
        _ROWS, name="name", id="id", attrs="rest", cache=False, warm=False
    ) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def mixed(own) -> Iterator[Resolver]:
    paths = [_COUNTRIES, own._selection.bases[0].load_path]
    with Resolver.from_datapacks(datapack_paths=paths, warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize("source", ["own", "mixed"])
@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        ({"sex": "Male"}, {"custom/m"}),
        ({"sex": ["Male", "Female"]}, {"custom/m", "custom/f"}),
        ({"sex": "Female", "age": 15}, {"custom/f"}),
        ({"sex": "Female", "age": 1}, set()),
        ({"sex": "male"}, set()),
        ({"total": True}, {"custom/f"}),
        ({"total": 1}, set()),
        ({"total": np.bool_(True)}, {"custom/f"}),
        ({"total": [np.bool_(True)]}, {"custom/f"}),
        ({"age": np.bool_(True)}, set()),
        ({"age": 15.0}, {"custom/f"}),
    ],
)
def test_attributes_keep_only_the_records_that_have_them(
    request, source, attributes, expected
):
    resolver = request.getfixturevalue(source)
    context = {"attributes": attributes}
    result = resolver.resolve("Enrolment", context=context)
    found = {result.entity_id} if result.is_resolved else set()
    if result.is_ambiguous:
        found = {candidate.entity_id for candidate in result.candidates}
    assert found == expected
    [row] = resolver.bulk(values=["Enrolment"], context=context).source
    assert (row.status, row.entity_id) == (result.status, result.entity_id)


@pytest.mark.parametrize(
    "value", [Decimal("1.0"), b"Female", None, [], {"eq": 1}, [None]]
)
def test_attribute_values_that_nothing_can_equal_are_refused(value):
    with pytest.raises(ValueError, match="attributes"):
        ResolutionContext(attributes={"age": value})


@pytest.mark.parametrize("column", [pd.Series, pl.Series, np.array])
def test_a_column_of_attributes_has_a_value_for_each_row(own, column):
    context = {"attributes": {"sex": column(["Male", "Female", "Other"]), "age": 1}}
    rows = own.bulk(["Enrolment"] * 3, context=context).source
    assert [row.entity_id for row in rows] == ["custom/m", None, None]
    with pytest.raises(ValueError, match=r"attributes.*bulk"):
        own.resolve("Enrolment", context=context)


def test_an_empty_cell_does_not_filter_on_the_attribute(own):
    context = {"attributes": {"sex": pd.Series(["Male", None])}}
    rows = own.bulk(["Enrolment"] * 2, context=context).source
    assert [row.status for row in rows] == ["resolved", "ambiguous"]
    for empty in ("", None, float("nan")):
        assert (
            own.resolve("Enrolment", context={"attributes": {"sex": empty}}) == rows[1]
        )


def test_explain_names_the_value_that_an_attribute_filter_left_out(own):
    result = own.resolve("Enrolment", context={"attributes": {"sex": "male"}})
    assert result.reasons == ("filtered_by_constraint",)
    [rule] = result.explain().applied_rules
    assert "custom/f has the value 'Female' for 'sex'" in rule


def test_attributes_filter_every_domain(mixed):
    with pytest.warns(UserWarning, match="colour"):
        assert mixed.resolve_id("France", context={"attributes": {"colour": 1}}) is None


def test_parse_and_snap_apply_attributes(own):
    context = {"attributes": {"sex": "Male"}}
    [mention] = own.parse("Enrolment rose.", context=context).entities
    assert mention.entity_id == "custom/m"
    ids = ["custom/f", "custom/m"]
    assert own.snap(query="Enrolment", candidates=ids, context=context) == "custom/m"


@pytest.mark.parametrize(
    "context",
    [
        {"country": "GB"},
        {"country": "Germany"},
        {"parent_ids": ("custom/f",)},
        {"as_of": "2020-01-01"},
        ResolutionContext(country="GB"),
    ],
    ids=str,
)
@pytest.mark.parametrize(
    "call",
    [
        lambda r, c, d: r.resolve("Enrolment", context=c, domain=d),
        lambda r, c, d: r.resolve(None, context=c, domain=d),
        lambda r, c, d: r.bulk(
            values=["Enrolment"], context=c, domain=d, on_error="null"
        ),
        lambda r, c, d: r.snap(
            query="Enrolment", candidates=["custom/f"], context=c, domain=d
        ),
        lambda r, c, d: r.parse("Enrolment rose.", context=c, domain=d),
    ],
    ids=["resolve", "no text", "bulk", "snap", "parse"],
)
def test_a_key_that_no_searched_domain_applies_is_refused(own, mixed, call, context):
    for resolver, domain in ((own, None), (mixed, "custom")):
        with pytest.raises(UnknownContextKeyError) as caught:
            call(resolver, context, domain)
        assert caught.value.valid == ["attributes", "entity_types"]
        assert caught.value.domains == ["custom"]
        assert "attributes" in str(caught.value)


def test_a_column_of_an_unusable_key_is_refused_whatever_on_error_says(own):
    values = ["Enrolment"] * 2
    columns = [
        {"country": [None, "GB"]},
        {"country": [None, None]},
        {"as_of": ["n/a", "n/a"]},
    ]
    for context in columns:
        with pytest.raises(UnknownContextKeyError):
            own.bulk(values=values, context=context, on_error="null")
        with pytest.raises(UnknownContextKeyError):
            own.bulk(values=[None, None], context=context, on_error="null")


def test_a_key_that_one_domain_applies_is_accepted(mixed):
    context = {"country": "FR"}
    assert mixed.resolve_id("France", context=context) == "country/FRA"
    assert mixed.resolve_id("Germany", context=context) is None


_MINISTRIES = [
    {"id": "old", "name": "Ministry of Trade", "start": None, "end": "2019-01-01"},
    {"id": "new", "name": "Ministry of Trade", "start": date(2019, 1, 1), "end": " "},
    {"id": "gone", "name": "Harbour Office", "end": np.datetime64("2005-07-01")},
    {"id": "always", "name": "Treasury Desk", "start": float("nan")},
]


@pytest.mark.parametrize("domain", ["geo", "org", "custom", "ministries"])
def test_as_of_finds_the_record_that_is_valid_on_the_day(domain):
    with Resolver.from_records(
        _MINISTRIES,
        name="name",
        id="id",
        attrs="rest",
        domain=domain,
        valid_from="start",
        valid_until="end",
        cache=False,
        warm=False,
    ) as own:
        old, new = f"{domain}/old", f"{domain}/new"
        name = "Ministry of Trade"
        assert own.entity(new).valid_from == date(2019, 1, 1)
        assert own.entity(old).valid_until == date(2019, 1, 1)
        assert own.entity(new).attributes == {}
        assert own.resolve(name).is_ambiguous

        for day, expected in {"2018-12-31": old, "2019-01-01": new}.items():
            context = {"as_of": day}
            assert own.resolve_id(name, context=context) == expected
            assert own.resolve_id("Treasury Desk", context=context) is not None
            [mention] = own.parse(f"The {name} said.", context=context).entities
            assert mention.entity_id == expected
            assert (
                own.snap(query=name, candidates=[old, new], context=context) == expected
            )

        assert own.resolve_id("Harbour Office") == f"{domain}/gone"
        gone = own.resolve("Harbour Office", context={"as_of": "2005-07-01"})
        assert gone.status == "no_match"
        assert gone.reasons == ("filtered_by_constraint",)

        days = np.array(["2019-01-01", "2018-12-31", "NaT"], dtype="datetime64[D]")
        for column in (days, pd.Series(["2019-01-01", "2018-12-31", " "])):
            with pytest.warns(UserWarning, match="no date in 1 row"):
                rows = own.bulk([name] * 3, context={"as_of": column}).source
            assert [row.entity_id for row in rows] == [new, old, None]
            assert rows[2].is_ambiguous

        # An error counts the rows and gives the position of the first.
        for bad in ("01/06/2018", 2018, ["2018-06-01"]):
            column = pd.Series(["2019-01-01", bad, bad], dtype=object)
            with pytest.raises(ValueError, match=r"2 rows.* position 1") as raised:
                own.bulk([name] * 3, context={"as_of": column})
            assert "World Bank" not in str(raised.value)
            assert "validation error" not in str(raised.value)
            rows = own.bulk([name] * 3, context={"as_of": column}, on_error="null")
            assert [row.status for row in rows] == ["resolved", "error", "error"]
            # A row without a text asks nothing, so its date does not matter.
            with warnings.catch_warnings(action="error"):
                blank = own.bulk([name, "", " "], context={"as_of": column})
            assert blank.summary().blank == 2


@pytest.mark.parametrize("with_places", [False, True])
def test_a_record_out_of_date_does_not_match_another_one(with_places, tmp_path):
    rows = [
        {"id": "late", "name": "Uhuru Hospital", "start": "1975-01-01"},
        {"id": "near", "name": "Uhuru Hospitals", "start": None},
    ]
    records = RecordSource(
        "records", name="name", id="id", codes={"reg": "id"}, valid_from="start"
    )
    sources = [Modules(["geo.countries"]), records] if with_places else [records]
    spec = ResolverSpec(sources=sources)
    with Resolver.from_spec(spec, inputs={"records": rows}) as own:
        context = {"as_of": "1960-01-01"}
        dates = "custom/late) is not valid on 1960-01-01, because it is valid from 1975"
        queries = [
            {"text": "Uhuru Hospital"},
            {"text": "The Uhuru Hospital"},
            {"text": "Uhuru Hospital (UH)"},
            {"text": "late", "from_system": "reg"},
        ]
        for query in queries:
            assert own.resolve_id(**query) == "custom/late"
            result = own.resolve(**query, context=context)
            assert result.status == "no_match"
            assert result.reasons == ("filtered_by_constraint",)
            assert result.candidates[0].entity_id == "custom/late"
            assert any(dates in rule for rule in result.explain().applied_rules)

        name = "Uhuru Hospital"
        assert own.resolve_id("Uhuru Hospitals", context=context) == "custom/near"
        near = ["Uhuru Hospitals"]
        assert own.snap(query=name, candidates=near, context=context) is None
        assert not own.parse(f"The {name} opened.", context=context).entities
        with pytest.warns(UserWarning) as caught:
            assert own.bulk([name], to="name", context=context) == [None]
        assert dates in str(caught[0].message)
        path = tmp_path / "review.csv"
        own.bulk([name], context=context).to_review(path)
        with path.open(encoding="utf-8-sig") as file:
            [row] = csv.DictReader(file)
        assert dates in row["match_reason"]


def test_a_cached_build_has_the_dates_of_its_own_table():
    def open_until(day: str | None) -> Resolver:
        rows = [{"name": "Harbour Office", "end": day}]
        return Resolver.from_records(rows, name="name", valid_until="end", warm=False)

    for day in ("2005-07-01", "2010-01-01"):
        with open_until(day) as own:
            [found] = own.bulk(["Harbour Office"]).source
            assert own.entity(found.entity_id).valid_until == date.fromisoformat(day)
    # Blank cells give no date, so nothing can apply one.
    with open_until(None) as own, pytest.raises(UnknownContextKeyError):
        own.resolve("Harbour Office", context={"as_of": "2020-01-01"})
