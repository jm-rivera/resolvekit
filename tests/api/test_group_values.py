"""``Group.contains()`` and ``group_of()``: membership of a value or a column."""

from __future__ import annotations

import json
import shutil
import warnings
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd
import polars as pl
import pytest

import resolvekit as rk
from resolvekit import (
    GroupCoverageError,
    Resolver,
    UnknownCodeSystemError,
    UnknownGroupSourceError,
)
from resolvekit.core.groups import catalogue, lookup
from resolvekit.core.module_registry import get_module_path

GEO = ["geo.countries", "geo.regions", "geo.continents", "geo.continental_unions"]
INCOME = "World Bank income groups"
LOWER, UPPER, HIGH = "Lower middle income", "Upper middle income", "High income"


@pytest.fixture(scope="module")
def geo() -> Iterator[Resolver]:
    with Resolver.from_modules(module_ids=GEO, warm=False) as resolver:
        yield resolver


def _message(caught: pytest.WarningsRecorder) -> str:
    """Return the only warning, which has to point at this file."""
    [warning] = caught
    assert warning.filename == __file__
    return str(warning.message)


# --- What a value stands for -------------------------------------------------


@pytest.mark.parametrize("value", ["France", "FR", "FRA", "country/FRA", "Frankreich"])
def test_one_value_gives_a_bool(geo, value):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert geo.group("EU").contains(value) is True
        assert geo.group("NATO").contains(value) is True
        assert geo.group("ASEAN").contains(value) is False


def test_the_members_are_those_of_the_date(geo):
    assert geo.group("EU", as_of="2020-01-31").contains("United Kingdom")
    assert not geo.group("EU", as_of="2020-02-01").contains("United Kingdom")


def test_the_publishers_own_names_come_first(geo):
    own = geo.group("Africa", source="OECD")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        # "Congo" is one country to the OECD, and "Africa unspecified" one line.
        names = ["Congo", "Africa unspecified", "Africa, regional", "Mekong Delta"]
        assert own.contains(names[:3]) == [True] * 3
        assert geo.group("Asia", source="OECD").contains(names[3])

    # The African Union does not say which one it means.
    with pytest.warns(UserWarning) as caught:
        assert geo.group("African Union").contains("Congo") is False
    message = _message(caught)
    assert "country/COD" in message
    assert "country/COG" in message
    assert "ambiguous" in message


def test_every_group_recognizes_the_names_that_it_returns(geo):
    unread = {}
    for group in geo.groups():
        names = group.members(to="name")
        inside = group.contains(names)
        if not all(inside):
            unread[group.id] = [
                n for n, is_in in zip(names, inside, strict=True) if not is_in
            ]
    assert unread == {}

    # Not only as spelt there, and not in a list without the place.
    world = geo.group("World", source="UN M.49")
    assert world.contains(["ANTARCTICA", " saint martin "]) == [True, True]
    assert geo.group_of("Saint Martin", source=INCOME) == HIGH
    with pytest.warns(UserWarning) as caught:
        assert geo.group("EU").contains("Saint Martin") is False
    assert "ambiguous" in _message(caught)


def test_a_name_that_several_places_share_stays_ambiguous(geo):
    """Both countries are members, and "Congo" is the canonical name of neither."""
    for name, source in (("Africa", "WHO"), ("Africa", "FAO"), ("Africa", "ILO")):
        with pytest.warns(UserWarning) as caught:
            assert geo.group(name, source=source).contains("Congo") is False
        assert "ambiguous" in _message(caught)


# Rows of the OECD's table of aid by recipient for 2024, in millions of dollars.
AID = [
    ("AFG", "Afghanistan", 1556.4),
    ("F_X", "Africa unspecified", 1923.8),
    ("COG", "Congo", 102.0),
    ("COD", "Democratic Republic of the Congo", 1872.4),
    ("F3_X", "Eastern Africa unspecified", 311.1),
    ("KEN", "Kenya", 1382.6),
    ("XKV", "Kosovo", 177.4),
    ("LDC", "Least developed countries", 30403.9),
    ("F6_X", "Sub-Saharan Africa unspecified", 2889.1),
]


@pytest.mark.parametrize(
    ("column", "from_system"), [(1, None), (0, None), (0, "oecd:dotstat")]
)
def test_the_oecd_table_has_one_total_for_africa(geo, column, from_system):
    values = [row[column] for row in AID]
    with pytest.warns(UserWarning):  # The line for the least developed countries.
        inside = geo.group("Africa", source="OECD").contains(
            values, from_system=from_system
        )
    total = sum(row[2] for row, is_in in zip(AID, inside, strict=True) if is_in)
    assert round(total, 1) == 8481.0


def test_a_country_wins_a_tie_with_another_kind_of_entity(tmp_path):
    with Resolver.from_records(
        [{"id": "one", "name": "Kenya"}],
        namespace="teams",
        id="id",
        name="name",
        cache=False,
        warm=False,
    ) as built:
        path = tmp_path / "teams"
        shutil.copytree(built._selection.bases[0].load_path, path)
    paths = [*map(get_module_path, GEO), path]
    with Resolver.from_datapacks(datapack_paths=paths, warm=False) as resolver:
        assert resolver.resolve("Kenya").is_ambiguous
        assert resolver.group("Africa").contains(["Kenya"]) == [True]


def test_codes(geo):
    union = geo.group("EU")
    assert union.contains(["250", "840"], from_system="iso_numeric") == [True, False]
    assert union.contains([250.0, np.nan], from_system="iso_numeric") == [True, False]
    assert union.contains(
        pd.Series([250, 840]), from_system="iso_numeric"
    ).tolist() == [
        True,
        False,
    ]
    africa = geo.group("Africa", source="OECD")
    codes = ["KEN", "F_X", "FRA"]
    assert africa.contains(codes, from_system="oecd:dotstat") == [True, True, False]
    with pytest.raises(UnknownCodeSystemError):
        union.contains("FRA", from_system="nope")


@pytest.mark.parametrize("value", [250, 250.0, "250", ["France", "250"], [None, 250]])
def test_a_number_needs_a_code_system(geo, value):
    for call in (
        geo.group("EU").contains,
        lambda one: geo.group_of(one, source=INCOME),
    ):
        with pytest.raises(ValueError, match='from_system="iso_numeric"'):
            call(value)


# --- Shapes ------------------------------------------------------------------

ROWS = ["Kenya", None, "France", "Kenya"]
INSIDE = [True, False, False, True]


@pytest.mark.parametrize(
    ("values", "inside", "labels"),
    [
        (ROWS, INSIDE, [LOWER, None, HIGH, LOWER]),
        (tuple(ROWS), tuple(INSIDE), (LOWER, None, HIGH, LOWER)),
        ([], [], []),
        (None, False, None),
        (float("nan"), False, None),
        (pd.NA, False, None),
        ([pd.NA, pd.NaT, np.nan], [False] * 3, [None] * 3),
    ],
)
def test_the_answer_has_the_shape_of_the_input(geo, values, inside, labels):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert geo.group("Africa").contains(values) == inside
        as_of = "2026-12-01"
        assert geo.group_of(values, source=INCOME, as_of=as_of) == labels


def test_columns_keep_their_type_index_and_name(geo):
    africa = geo.group("Africa")
    labels = [LOWER, None, HIGH, LOWER]
    as_of = "2026-12-01"

    column = pd.Series(ROWS, index=[7, 7, 8, 9], name="place")
    pd.testing.assert_series_equal(
        africa.contains(column), pd.Series(INSIDE, index=column.index, name="place")
    )
    pd.testing.assert_series_equal(
        geo.group_of(column, source=INCOME, as_of=as_of),
        pd.Series(labels, index=column.index, name="place", dtype=object),
    )
    assert column[africa.contains(column)].tolist() == ["Kenya", "Kenya"]
    assert africa.contains(pd.Series(["Kenya"], dtype="category")).dtype == bool

    frame = pl.Series("place", ROWS)
    inside = africa.contains(frame)
    assert (inside.name, inside.dtype, inside.to_list()) == (
        "place",
        pl.Boolean,
        INSIDE,
    )
    named = geo.group_of(frame, source=INCOME, as_of=as_of)
    assert (named.name, named.dtype, named.to_list()) == ("place", pl.String, labels)

    array = africa.contains(np.array(ROWS, dtype=object))
    assert array.dtype == bool
    assert array.tolist() == INSIDE


def test_a_resolver_without_countries_reads_what_it_can():
    with (
        Resolver.from_modules(module_ids=GEO[-1:], warm=False) as resolver,
        pytest.warns(UserWarning) as caught,
    ):
        values = ["country/FRA", "France"]
        assert resolver.group("EU").contains(values) == [True, False]
    assert "'France'" in _message(caught)


def test_what_is_no_column_is_refused(geo):
    for values in (pd.DataFrame({"a": ["Kenya"]}), (one for one in ROWS), True):
        with pytest.raises(TypeError):
            geo.group("EU").contains(values)


# --- Rows that need a look ---------------------------------------------------


def test_one_warning_counts_rows_by_reason(geo):
    values = [
        *["Zzyzx"] * 3,
        *["Congo"] * 2,
        "Africa unspecified",
        "Eastern Africa, regional",
        "Kenya",
    ]
    with pytest.warns(UserWarning) as caught:
        assert geo.group("African Union").contains(values) == [False] * 7 + [True]
    _, *notes = _message(caught).splitlines()
    assert [" ".join(n.split()[:2]) for n in notes] == ["3 rows", "2 rows", "2 rows"]
    assert "Zzyzx" in notes[0]
    assert "Congo" in notes[1]
    assert "Eastern Africa, regional" in notes[2]


def test_a_line_that_another_definition_counts(geo):
    lines = ["Africa unspecified", "Eastern Africa unspecified"]
    with pytest.warns(UserWarning) as caught:
        assert geo.group("Africa").contains([*lines, "Kenya"]) == [False, False, True]
    call = 'group("Africa", source="OECD")'
    assert call in _message(caught)
    assert eval(call, {"group": geo.group}).contains(lines) == [True, True]

    # By code too, and on a date that the other list covers.
    with pytest.warns(UserWarning) as caught:
        geo.group("Africa").contains(["F_X"], from_system="oecd:dotstat")
    assert call in _message(caught)

    # The Asian line is in no other definition of Africa.
    with pytest.warns(UserWarning) as caught:
        geo.group("Africa").contains("Asia unspecified")
    assert "group(" not in _message(caught)


def test_a_place_of_another_kind_is_reported(geo):
    with pytest.warns(UserWarning) as caught:
        assert geo.group("EU").contains(["World", "France"]) == [False, True]
    assert "'World'" in _message(caught)


def test_unknown_codes_name_the_system_that_has_them(geo):
    typos = [f"Zzyzx {number}" for number in range(6)]
    for values in (["F_X", "F3_X", "KEN"], [*typos, "F_X"]):
        with pytest.warns(UserWarning) as caught:
            assert not geo.group("Africa").contains(values)[-2]
        assert 'from_system="oecd:dotstat"' in _message(caught)


def test_a_former_member_is_no_line_of_another_list(small):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        old = small.group("Bloc", as_of="2000-01-01")
        assert old.contains("East African Community") is True
        assert small.group("Bloc").contains("East African Community") is False


# --- group_of ----------------------------------------------------------------


def test_one_date(geo):
    def group(as_of):
        return geo.group_of("Kenya", source=INCOME, as_of=as_of)

    assert group("2010-01-01") == group(date(2010, 1, 1)) == "Low income"
    assert group(datetime(2020, 1, 1, 12)) == LOWER
    with pytest.raises(GroupCoverageError) as caught:
        group("1980-01-01")
    assert caught.value.history_from is not None
    for year in (2010, "2010", 2010.0):
        for call in (
            group,
            lambda as_of: geo.group("EU", as_of=as_of),
            lambda as_of: geo.groups("EU", as_of=as_of),
            lambda as_of: geo.within("EU", as_of=as_of),
        ):
            with pytest.raises(ValueError, match="2010-12-31") as year_error:
                call(year)
            assert "2011-07-01" in str(year_error.value)
    for wrong in ("soon", float("nan"), pd.NaT, pd.NA):
        with pytest.raises(ValueError):
            group(wrong)
    for wrong in (pd.Period("2010-01-01"), b"2010-01-01", True, 5, object()):
        with pytest.raises(TypeError):
            group(wrong)


def test_income_groups_by_data_year(geo):
    """The World Bank's table has China as upper middle income for 2010."""
    found = geo.group_of(
        ["China"] * 2, source=INCOME, as_of=["2010-12-31", f"{2010 + 1}-07-01"]
    )
    assert found == [LOWER, UPPER]


DAYS = ["2010-01-01", "2020-01-01", "2010-01-01"]


@pytest.mark.parametrize(
    "as_of",
    [
        DAYS,
        [date.fromisoformat(day) for day in DAYS],
        pd.Series(DAYS, index=[5, 6, 7]),
        pd.Series(pd.to_datetime(DAYS)),
        pl.Series(DAYS).str.to_date(),
        np.array(DAYS, dtype="datetime64[ns]"),
    ],
)
def test_a_column_of_dates(geo, as_of):
    values = ["Kenya", "Kenya", "France"]
    expected = ["Low income", LOWER, HIGH]
    assert geo.group_of(values, source=INCOME, as_of=as_of) == expected
    column = geo.group_of(pd.Series(values), source=INCOME, as_of=as_of)
    assert column.tolist() == expected


def test_countries_in_none_of_the_groups_are_counted(geo):
    values = ["Kenya", "Venezuela", "Venezuela", "Ethiopia"]
    source = "World Bank income groups"
    expected = ["Lower middle income", None, None, None]
    for as_of in ("2025-07-01", ["2025-07-01"] * 4):
        with pytest.warns(UserWarning) as caught:
            assert geo.group_of(values, source=source, as_of=as_of) == expected
        assert "3 rows" in _message(caught)
        assert "Venezuela" in _message(caught)
    # A list with one group leaves out most countries by design.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert geo.group_of(["Kenya"], source="EU Member states") == [None]


def test_rows_without_an_answer_for_their_date(geo):
    days = pd.Series(pd.to_datetime(["1980-01-01", "1985-01-01", None, "2010-01-01"]))
    with pytest.warns(UserWarning) as caught:
        found = geo.group_of(["Kenya"] * 4, source=INCOME, as_of=days)
    assert found == [None, None, None, "Low income"]
    _, early, undated = _message(caught).splitlines()
    assert "2 rows" in early
    assert "1 row " in undated

    # A missing value has no group, whatever its date.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert geo.group_of([None], source=INCOME, as_of=["1980-01-01"]) == [None]


@pytest.mark.parametrize(
    "missing",
    [
        [None],
        [float("nan")],
        [pd.NaT],
        [pd.NA],
        pd.Series([pd.NaT]),
        pd.Series([None], dtype=object),
        pl.Series([None], dtype=pl.Date),
        np.array(["NaT"], dtype="datetime64[D]"),
    ],
)
def test_a_missing_date_gives_no_group(geo, missing):
    with pytest.warns(UserWarning) as caught:
        assert geo.group_of(["Kenya"], source=INCOME, as_of=missing) == [None]
    assert "1 row without a date" in _message(caught)


@pytest.mark.parametrize(
    "as_of",
    [
        pd.Series(pd.period_range("2010-01-01", periods=1)),
        [pd.Period("2010-01-01")],
        [b"2010-01-01"],
        pl.Series([b"2010-01-01"]),
        np.array([True]),
        [True],
        [object()],
    ],
)
def test_a_column_of_something_else_is_refused(geo, as_of):
    with pytest.raises(TypeError):
        geo.group_of(["Kenya"], source=INCOME, as_of=as_of)


@pytest.mark.parametrize(
    ("values", "as_of"),
    [
        (["Kenya"], ["2010-01-01"] * 2),
        ("Kenya", ["2010-01-01"]),
        (["Kenya"], [2010]),
        (["Kenya"], pd.Series(["2010"])),
    ],
)
def test_a_column_of_dates_that_does_not_fit(geo, values, as_of):
    with pytest.raises(ValueError):
        geo.group_of(values, source=INCOME, as_of=as_of)


@pytest.mark.parametrize("source", ["World Bank", "UN M.49", "OECD"])
def test_a_source_must_place_each_country_once(geo, source):
    with pytest.raises(ValueError) as caught:
        geo.group_of("Kenya", source=source)
    calls = [line for line in str(caught.value).splitlines() if "group_of(v" in line]
    found = [
        eval(call, {"group_of": geo.group_of, "values": "Kenya"}) for call in calls
    ]
    assert any(found)


def test_a_list_with_one_group_tells_who_was_a_member_on_each_date(geo):
    union = "EU Member states"
    values = ["United Kingdom", "United Kingdom", "Norway"]
    days = ["2020-01-31", "2020-02-01", "2020-01-31"]
    found = geo.group_of(values, source=union, as_of=days)
    assert found == ["European Union", None, None]
    assert geo.group_of("France", source="NATO") is not None


def test_a_list_with_overlapping_groups_names_a_country_in_two(geo):
    with pytest.raises(ValueError) as caught:
        geo.group_of("Kenya", source="UN Least developed countries")
    message = str(caught.value)
    named = [n for n in geo.group("World").countries(to="name") if f" {n} " in message]
    [call] = [line for line in message.splitlines() if ".contains(" in line]
    scope = {"group": geo.group, "values": named}
    assert eval(call, scope) == [True]


def test_an_unknown_source(geo):
    with pytest.raises(UnknownGroupSourceError):
        geo.group_of("France", source="Nobody")


def test_module_level(geo):
    with rk.override(geo):
        assert rk.group_of("France", source=INCOME) == HIGH
        assert rk.group("EU").contains("France") is True
    with Resolver.from_modules(module_ids=GEO, warm=False) as resolver:
        group = resolver.group("EU")
    with pytest.raises(RuntimeError):
        group.contains("France")
    with pytest.raises(RuntimeError):
        resolver.group_of("France", source=INCOME)


# --- A small catalogue -------------------------------------------------------


@pytest.fixture
def small(monkeypatch) -> Iterator[Resolver]:
    """A publisher with a line that the packs hold without its code."""
    published: dict[str, Any] = {
        "id": "Club.Region",
        "publisher": "Club",
        "name": "Regions",
        "edition": "2024",
        "read": "2024-01-01",
        "url": "https://example.org",
        "licence": "CC0",
        "partition": True,
        "fixed": True,
        "code_system": "oecd:dotstat",
        "groups": [
            {
                "id": "groups/Club.East",
                "name": "East",
                "members": [
                    "country/KEN",
                    ["EastAfricanCommunity", None, None, None, "EAC"],
                    [None, None, None, "Lake", "LAKE"],
                ],
            },
            {"id": "groups/Club.West", "name": "West", "members": ["country/GHA"]},
        ],
    }
    left = ["EastAfricanCommunity", None, "2010-01-01"]
    dated: dict[str, Any] = {
        **{k: published[k] for k in ("publisher", "read", "url", "licence")},
        "id": "Club.Bloc",
        "name": "Blocs",
        "groups": [
            {"id": "groups/Club.Bloc", "name": "Bloc", "members": [left]},
        ],
    }
    payload = json.dumps(
        {"publishers": [{"name": "Club"}], "lists": [published, dated]}
    )
    caches = (
        catalogue.load_catalogue,
        lookup.shipped_groups,
        lookup.publisher_labels,
        lookup.publisher_codes,
        lookup._agreed_labels,
    )
    for cache in caches:
        cache.cache_clear()
    monkeypatch.setattr(catalogue, "_read_catalogue", payload.encode)
    with Resolver.from_modules(module_ids=GEO, warm=False) as resolver:
        yield resolver
    for cache in caches:
        cache.cache_clear()


def test_the_publishers_own_codes(small):
    east = small.group("East")
    codes = ["EAC", "LAKE", "KEN", "GHA"]
    inside = [True, True, True, False]
    assert east.contains(codes) == inside
    assert east.contains(codes, from_system="oecd:dotstat") == inside
    assert small.group_of(codes, source="Club Regions", from_system="oecd:dotstat") == [
        "East",
        "East",
        "East",
        "West",
    ]
    assert east.members(to="oecd:dotstat") == ["KEN", "EAC", "LAKE"]
    # They are codes of that system only.
    with pytest.warns(UserWarning):
        assert east.contains("LAKE", from_system="iso3") is False


def test_a_fixed_list_ignores_the_dates(small):
    for as_of in ("1900-01-01", ["1900-01-01"]):
        with pytest.warns(UserWarning):
            found = small.group_of(["Kenya"], source="Club Regions", as_of=as_of)
        assert found == ["East"]
