"""``Group.contains()`` and ``group_of()``: membership of a value or a column."""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import warnings
from collections.abc import Iterator
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import polars as pl
import pyarrow as pa
import pytest

import resolvekit as rk
from resolvekit import (
    GroupCoverageError,
    ResolutionError,
    Resolver,
    UnknownCodeSystemError,
    UnknownGroupSourceError,
)
from resolvekit._core.api import group_columns, group_values, groups
from resolvekit._core.groups import catalogue, lookup
from resolvekit._core.module_registry import get_module_path
from resolvekit._core.store import sqlite as sqlite_store
from resolvekit._core.util.pandas_text import text_dtype
from resolvekit.capabilities import (
    DefaultMatching,
    ForDomain,
    Match,
    Question,
    Reject,
)
from tests.capabilities.helpers import Exact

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


# What a value stands for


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

    # NATO does not say which one it means.
    with pytest.warns(UserWarning) as caught:
        assert geo.group("NATO").contains("Congo") is False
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

    # Other spellings are read too. For the EU, the name is ambiguous.
    world = geo.group("World", source="UN M.49")
    assert world.contains(["ANTARCTICA", " saint martin "]) == [True, True]
    assert geo.group_of("Saint Martin", source=INCOME) == HIGH
    with pytest.warns(UserWarning) as caught:
        assert geo.group("EU").contains("Saint Martin") is False
    assert "ambiguous" in _message(caught)


def test_a_shared_name_counts_if_every_place_that_has_it_is_a_member(geo):
    """ "Congo" is a name of two countries, and the canonical name of neither."""
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        for name, source in (("AU", None), ("Africa", "WHO"), ("Africa", "ILO")):
            # group() warns about the terms of the WHO.
            [group] = geo.groups(name, source=source)
            assert group.contains("Congo") is True
        region = geo.group_of("Congo", source="World Bank regions")
    assert region == "Sub-Saharan Africa"

    # Only one of them is in the group, or they are in two.
    with pytest.warns(UserWarning) as caught:
        assert geo.group("OPEC").contains("Congo") is False
    assert "ambiguous" in _message(caught)
    with pytest.warns(UserWarning) as caught:
        days = ["1990-07-01", "2026-12-01"]
        found = geo.group_of(["Guiana", "Congo"], source=INCOME, as_of=days)
    assert found == [None, None]
    assert "2 rows ambiguous" in _message(caught)


def _with_links(
    tmp_path: Path, links: list[tuple[str, str, str | None, str | None]]
) -> Resolver:
    """Open the countries with a pack that links some of them to an alliance."""
    path = tmp_path / "teams"
    with Resolver.from_records(
        [{"id": "alliance", "name": "Alliance"}],
        namespace="teams",
        id="id",
        name="name",
        cache=False,
        warm=False,
    ) as built:
        shutil.copytree(built._selection.bases[0].load_path, path)
    with closing(sqlite3.connect(path / "entities.sqlite")) as db, db:
        db.executemany(
            "INSERT INTO relations"
            " (entity_id, relation_type, target_id, valid_from, valid_until)"
            " VALUES (?, 'member_of', ?, ?, ?)",
            links,
        )
    return Resolver.from_datapacks(
        datapack_paths=[get_module_path("geo.countries"), path], warm=False
    )


def test_a_name_is_not_in_a_group_if_not_every_place_with_it_was_read(tmp_path):
    """The thirty teams are members, but matching stops before it has read them all."""
    records = [{"id": f"t{number}", "name": "Town Team"} for number in range(30)]
    with Resolver.from_records(
        [*records, {"id": "club", "name": "Club"}],
        namespace="teams",
        id="id",
        name="name",
        cache=False,
        warm=False,
    ) as built:
        path = tmp_path / "teams"
        shutil.copytree(built._selection.bases[0].load_path, path)
    with closing(sqlite3.connect(path / "entities.sqlite")) as db, db:
        db.executemany(
            "INSERT INTO relations (entity_id, relation_type, target_id)"
            " VALUES (?, 'member_of', 'teams/club')",
            [(f"teams/t{number}",) for number in range(30)],
        )
    with Resolver.from_datapacks(datapack_paths=[path], warm=False) as resolver:
        with pytest.warns(UserWarning) as caught:
            assert resolver.group("Club").contains("Town Team") is False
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


# Shapes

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
        pd.Series(labels, index=column.index, name="place", dtype=text_dtype()),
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


def test_polars_columns_need_no_numpy(geo, monkeypatch):
    names = ["Kenya", None, "France", "Zzyzx", "France"]
    dates = [
        date(2020, 1, 1),
        date(2020, 1, 1),
        None,
        date(2020, 1, 1),
        date(1995, 1, 1),
    ]
    monkeypatch.setitem(sys.modules, "numpy", None)
    for kind in (pl.String, pl.Categorical):
        column = pl.Series(names, dtype=kind)
        with pytest.warns(UserWarning, match="1 row not recognized: 'Zzyzx'"):
            answers = geo.group("EU").contains(column)
        assert answers.to_list() == [False, False, True, False, True]
        with pytest.warns(UserWarning, match="1 row without a date"):
            groups = geo.group_of(column, source=INCOME, as_of=pl.Series(dates))
        assert groups.to_list() == [
            "Lower middle income",
            None,
            None,
            None,
            "High income",
        ]


def test_an_empty_column_keeps_its_type(geo):
    empty = pl.Series("place", [], dtype=pl.String)
    assert geo.group("EU").contains(empty).dtype == pl.Boolean
    assert geo.group_of(empty, source=INCOME, as_of=empty).dtype == pl.String
    column = pd.Series([], dtype="category")
    assert geo.group("EU").contains(column).dtype == bool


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


# Rows that need a look


def test_one_warning_counts_rows_by_reason(geo):
    values = [
        *["Zzyzx"] * 3,
        *["Saint Martin"] * 2,
        "Africa unspecified",
        "Eastern Africa, regional",
        "Kenya",
    ]
    with pytest.warns(UserWarning) as caught:
        assert geo.group("African Union").contains(values) == [False] * 7 + [True]
    _, *notes = _message(caught).splitlines()
    assert [" ".join(n.split()[:2]) for n in notes] == ["3 rows", "2 rows", "2 rows"]
    assert "Zzyzx" in notes[0]
    assert "Saint Martin" in notes[1]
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


def test_a_spelling_correction_is_named(geo):
    guesses = ["Frnace", "Grmany", "France", "Grmany"]
    names = {text: geo.resolve(text, to="name") for text in guesses}
    for ask, answer in (
        (geo.group("High income").contains, True),
        (lambda one: geo.group_of(one, source=INCOME), HIGH),
    ):
        with pytest.warns(UserWarning) as caught:
            assert ask(guesses) == [answer] * 4
        note = _message(caught).splitlines()[-1]
        assert "3 rows" in note
        for text in ("Frnace", "Grmany"):
            assert f"{text!r} read as {names[text]}" in note
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert ask("France") == answer

    # The rows that are False are counted apart, in the same warning.
    with pytest.warns(UserWarning) as caught:
        assert geo.group("EU").contains(["Frnace", "Zzyzx"]) == [True, False]
    false, read = _message(caught).split("Check")
    assert "Zzyzx" in false
    assert "Frnace" not in false
    assert "Frnace" in read


@pytest.mark.parametrize(
    ("name", "source", "country", "elsewhere"),
    [
        ("Europe", None, "Kosovo", True),
        ("Asia", None, "Taiwan", True),
        ("World", None, "Kosovo", True),
        # No other list defines this region, and the packs have Kosovo in it.
        ("Southern Europe", None, "Kosovo", False),
    ],
)
def test_a_country_that_the_list_leaves_out_is_named(
    geo, name, source, country, elsewhere
):
    group = geo.group(name, source=source)
    with pytest.warns(UserWarning) as caught:
        assert group.contains([country, "Zzyzx", country]) == [False] * 3
    note = _message(caught).splitlines()[-1]
    assert "2 rows" in note
    assert country in note
    calls = [word for word in note.split(". ") if word.startswith("group(")]
    assert bool(calls) == elsewhere
    for call in calls:
        other = eval(call.partition(" counts")[0], {"group": geo.group})
        assert other.contains(country)


@pytest.mark.parametrize(
    ("name", "source", "values"),
    [
        # In another group of the list, or in no definition of the group.
        ("Europe", None, ["Kenya", "Cyprus", "Taiwan"]),
        ("Africa", None, ["Kosovo", "Taiwan"]),
        ("NATO", None, ["Kenya", "Kosovo", "Austria"]),
        ("LDCs", None, ["Germany", "Kenya"]),
        ("EU28", None, ["Kenya"]),
        ("Africa", "OECD", ["France", "United States"]),
        # Members on another date.
        ("EU", None, ["United Kingdom"]),
    ],
)
def test_a_country_that_is_simply_elsewhere_gives_no_warning(geo, name, source, values):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        found = geo.group(name, source=source).contains(values)
    assert found == [False] * len(values)


def test_a_code_that_the_world_bank_reused(geo):
    """The Bank has YUG for Serbia and Montenegro, after Yugoslavia had it."""
    days = ["1990-07-01", "2000-07-01"]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        for day, group in zip(days, (UPPER, LOWER), strict=True):
            assert geo.group_of("YUG", source=INCOME, as_of=day) == group
            opened = geo.group(group, source=INCOME, as_of=day)
            assert opened.contains(["YUG"]) == [True]
        found = geo.group_of(["YUG"] * 2, source=INCOME, as_of=days)
        assert found == [UPPER, LOWER]

    # Neither the line nor the country is in a group on these dates.
    with pytest.warns(UserWarning) as caught:
        found = geo.group_of(
            ["YUG", "YUG", "SUN"],
            source=INCOME,
            as_of=["1990-07-01", "2010-07-01", "2010-07-01"],
        )
    assert found == [UPPER, None, None]
    message = _message(caught)
    assert "2 rows" in message
    assert "'YUG'; 'SUN'" in message


def test_a_code_of_the_world_bank_that_chile_has_too(geo):
    """The Bank's CHI is the Channel Islands. The Olympic code is Chile's."""
    source, codes = "World Bank regions", ["CHI", "CHL", "CHI"]
    expected = [
        "Europe & Central Asia",
        "Latin America & Caribbean",
        "Europe & Central Asia",
    ]
    past = {"source": INCOME, "as_of": "2005-07-01"}
    with warnings.catch_warnings(action="error"):
        assert geo.group_of(codes, source=source) == expected
        assert geo.group("High income", **past).contains(codes) == [True, False, True]

    # In the caller's own data the code can name Chile too.
    rows = [{"iso3": "CHL", "alias": "CHI"}]
    with geo.augment(rows, link_on=["iso3"], add_aliases="alias") as own:
        with pytest.warns(UserWarning) as caught:
            assert own.group_of(codes, source=source) == expected
        message = _message(caught)
        assert "2 rows" in message
        assert "Channel Islands" in message
        assert "Chile" in message
        with pytest.warns(UserWarning) as caught:
            assert own.group("High income", **past).contains(["CHI", "CHL"]) == [
                True,
                False,
            ]
        assert "Chile" in _message(caught)


def test_a_former_member_is_no_line_of_another_list(small):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        old = small.group("Bloc", as_of="2000-01-01")
        assert old.contains("East African Community") is True
        assert small.group("Bloc").contains("East African Community") is False


# Reading the same column again


@pytest.fixture
def matched(monkeypatch) -> list[list[str]]:
    """The texts of each call that matches names."""
    calls: list[list[str]] = []
    bulk = Resolver.bulk

    def spy(self, *, values, **options):
        calls.append(list(values))
        return bulk(self, values=values, **options)

    monkeypatch.setattr(Resolver, "bulk", spy)
    return calls


@pytest.mark.filterwarnings("ignore::UserWarning")
def test_a_column_is_matched_once_for_all_groups(monkeypatch, matched):
    values = ["Frankreich", "Zzyzx", "Frnace", "Congo"]
    with Resolver.from_modules(module_ids=GEO, warm=False, cache_size=1) as resolver:

        def ask() -> list[Any]:
            groups = [resolver.group(name).contains(values) for name in ("EU", "AU")]
            return [*groups, resolver.group_of(values, source=INCOME)]

        first = ask()
        assert first[0] == [True, False, True, False]
        assert matched == [values]
        assert ask() == first
        assert matched == [values]
        # A code system reads the same text in another way.
        assert not resolver.group("EU").contains("Frankreich", from_system="iso3")
        assert matched.pop() == ["Frankreich"]

        resolver.diagnostics.cache.clear()
        assert ask() == first
        assert matched == [values] * 2

        with Resolver.from_modules(module_ids=GEO, warm=False) as other:
            other.group("EU").contains(values)
        assert matched == [values] * 3

        monkeypatch.setattr(group_values, "_REMEMBERED", 2)
        resolver.diagnostics.cache.clear()
        assert ask() == ask() == first
        known = resolver._group_finder.texts._known
        assert 0 < sum(map(len, known.values())) <= 2
        # New texts replace old ones when there is no more room.
        matched.clear()
        for name in ("Allemagne", "Italie", "Espagne", "Espagne"):
            assert resolver.group("EU").contains(name)
        assert matched == [["Allemagne"], ["Italie"], ["Espagne"]]
    assert not known  # Closing the resolver empties it.


def test_few_entity_types_are_remembered(monkeypatch):
    values = ["country/FRA", "country/KEN", "no/id", "France"]
    with Resolver.from_modules(module_ids=GEO, warm=False) as resolver:
        for limit in (3, 40):
            monkeypatch.setattr(groups, "_TYPES_KEPT", limit)
            # The members of the EU and three of the values have room together.
            for _ in range(2):
                eu = resolver.group("EU")
                assert len(eu.countries()) == 27
                assert eu.contains(values) == [True, False, False, True]
                assert [eu.contains(one) for one in values] == eu.contains(values)
                assert resolver.group("AU").contains("country/KEN")
                # Some of these are remembered, and there is no room for the rest.
                more = [*eu.countries()[:20], *(f"no/id{n}" for n in range(15))]
                assert eu.contains(more) == [True] * 20 + [False] * 15
                assert len(resolver._group_finder._types) <= limit


def test_what_can_change_is_matched_again(matched):
    """A capability of your own may answer differently, and a time limit cuts matching short."""

    def answer(questions: list[Question]) -> list[Match]:
        return [Match(id="country/FRA") for _ in questions]

    capability = Exact("teams", answer)
    options: list[dict[str, Any]] = [
        {"cache_size": 0},
        {"default_timeout": 60},
        {"capabilities": [DefaultMatching(), capability]},
    ]
    for option in options:
        matched.clear()
        with Resolver.from_modules(module_ids=GEO, warm=False, **option) as resolver:
            for _ in range(2):
                assert resolver.group("EU").contains("Frankreich")
        assert matched == [["Frankreich"]] * 2, option


def test_certain_answers_come_before_the_names_of_members():
    """A column of a group is read as ``bulk()`` reads it."""
    said = {
        "France": Reject(),
        "country/ESP": Reject(),
        "Africa, regional": Reject(),
        "Italy": Match(id="country/KEN"),
        "zzqx": Match(id="country/DEU"),
    }
    asked = []

    def answer(questions: list[Question]) -> list[Match | Reject | None]:
        asked.extend(question.text for question in questions)
        return [said.get(question.text) for question in questions]

    register = Exact("register", answer)
    values = [*said, "Austria"]
    inside = [False, False, False, False, True, True]
    for scoped in (register, ForDomain("geo", [register])):
        with Resolver.auto(
            domains=["geo", "org"],
            warm=False,
            capabilities=[DefaultMatching(), scoped],
        ) as resolver:
            with pytest.warns(UserWarning):
                assert resolver.group("EU").contains(values) == inside
            with pytest.warns(UserWarning):
                groups = resolver.group_of(values, source=INCOME)
            assert groups[:4] == [None] * 4
            assert groups[4:] == [HIGH] * 2
            # A lookup in a code system asks no capability.
            asked.clear()
            assert resolver.group("EU").contains(["FRA"], from_system="iso3") == [True]
            assert asked == []
    with (
        Resolver.auto(
            domains=["geo", "org"],
            warm=False,
            capabilities=[DefaultMatching(), ForDomain("org", [register])],
        ) as resolver,
        warnings.catch_warnings(),
    ):
        warnings.simplefilter("ignore")
        # What org rejects can still be a country.
        assert resolver.group("EU").contains(["France", "country/ESP"]) == [True] * 2
        africa = resolver.group("Africa", source="OECD")
        assert africa.contains(["Africa, regional"]) == [True]


def test_a_text_is_matched_again_after_a_search_failed(monkeypatch, matched):
    with Resolver.from_modules(module_ids=GEO, warm=False) as resolver:
        union = resolver.group("EU")
        with monkeypatch.context() as broken:
            # SQLite refuses the expression, as it would for a damaged index.
            for name in ("escape_fts5_query", "escape_fts5_query_tokens"):
                broken.setattr(sqlite_store, name, lambda *a, **k: '"')
            with pytest.raises(ResolutionError, match="store_error"):
                union.contains("Zzyzx")
        for _ in range(2):
            with pytest.warns(UserWarning):
                union.contains("Zzyzx")
    assert matched == [["Zzyzx"]] * 2


# group_of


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


@pytest.mark.parametrize("unit", ["Y", "M", "W", "7D"])
@pytest.mark.parametrize(
    "shape",
    [lambda c: c[0], lambda c: c, list, lambda c: pd.Series([*c], dtype=object)],
)
def test_a_numpy_unit_longer_than_a_day_is_refused(geo, unit, shape):
    """NumPy would read the year 2010 as 1 January."""
    days = np.array(["2010-07-01", "NaT"], f"datetime64[{unit}]")
    values = ["Kenya"] * 2
    with pytest.raises(ValueError):
        geo.group_of(values, source=INCOME, as_of=shape(days))
    if unit == "Y":
        with pytest.raises(ValueError, match="2010-12-31"):
            geo.bulk(values=values, to="iso3", context={"as_of": days})
    # NaT is a missing date in every unit.
    with pytest.warns(UserWarning):
        assert geo.group_of(values, source=INCOME, as_of=days[[1, 1]]) == [None] * 2


# Local time is on the day before in UTC, or on the day after.
_ZONES = ("Pacific/Auckland", "America/Los_Angeles")


@pytest.mark.parametrize("day", ["1960-07-01", "2011-07-01"])
def test_dates_of_every_type_mean_their_day(tmp_path, day):
    """The date before a change, the date of it, and a missing one."""
    before = str(date.fromisoformat(day) - timedelta(days=1))
    text = [f"{before}T23:59:59", f"{day}T00:00:00", None]
    local = pd.Series(pd.to_datetime(text))
    whole = [date.fromisoformat(before), date.fromisoformat(day), None]
    zoned = [local.dt.tz_localize(zone) for zone in _ZONES]
    units = ("s", "ms", "us", "ns")

    def arrow(values, dtype) -> pd.Series:
        return pd.Series(pa.array(values, dtype), dtype=pd.ArrowDtype(dtype))

    columns: list[Any] = [
        whole,
        [before, day, None],
        local.astype("category"),
        arrow([before, day, None], pa.string()),
        arrow([before, day, None], pa.string()).astype("category"),
        arrow([before, day, None], pa.dictionary(pa.int32(), pa.string())),
        *(arrow(whole, kind) for kind in (pa.date32(), pa.date64())),
        *(arrow([*local[:2], None], pa.timestamp(unit)) for unit in units),
        *(
            arrow([*times[:2], None], pa.timestamp(unit, zone))
            for times, zone in zip(zoned, _ZONES, strict=True)
            for unit in units
        ),
        *zoned,
        *(
            times.astype(f"datetime64[{u}, {z}]")
            for times, z in zip(zoned, _ZONES, strict=True)
            for u in units
        ),
        *(local.astype(f"datetime64[{unit}]") for unit in units),
        *(local.to_numpy().astype(f"datetime64[{u}]") for u in ("D", "h", "m", *units)),
        pl.Series(whole),
        *(pl.Series(local).dt.cast_time_unit(unit) for unit in ("ms", "us", "ns")),
        *(pl.Series(local).dt.replace_time_zone(zone) for zone in _ZONES),
        pd.Series(whole),
    ]
    links = [("country/KEN", "teams/alliance", day, None)]
    with _with_links(tmp_path, links) as resolver:
        for as_of in columns:
            found = _quiet(
                resolver.group_of, ["Kenya"] * 3, source="teams", as_of=as_of
            )
            kind = f"{type(as_of).__module__} {getattr(as_of, 'dtype', '')}"
            assert list(found) == [None, "Alliance", None], kind


@pytest.mark.parametrize(
    "unit", ["datetime64[ns]", "datetime64[us]", "datetime64[s]", "datetime64[D]"]
)
def test_a_link_can_end_on_a_day_that_nanoseconds_cannot_hold(tmp_path, unit):
    """They go from 1677 to 2262, and 9999-12-31 often stands for no end."""
    links = [
        ("country/CAN", "teams/alliance", "2010-01-01", "9999-12-31"),
        ("country/FRA", "teams/alliance", "1600-01-01", "2015-06-01"),
        ("country/ITA", "teams/alliance", "0001-01-01", "2262-04-11"),
    ]
    values = ["Canada", "France", "Italy", "Canada", "France", "Italy"]
    text = ["2012-01-01"] * 3 + ["2005-01-01", "2015-06-01", "2262-04-11"]
    days = np.array(text, unit)
    member = "Alliance"
    expected = [member, member, member, None, None, None]
    with _with_links(tmp_path, links) as resolver:
        for as_of in (text, days, pd.Series(days)):
            found = _quiet(resolver.group_of, values, source="teams", as_of=as_of)
            assert found == expected


def test_income_groups_by_data_year(geo):
    """The World Bank's table has China as upper middle income for 2010."""
    days = ["2010-12-31", "2011-06-30", "2011-07-01"]
    midnights = pd.Series(pd.to_datetime(days))
    for as_of in (days, midnights, midnights.to_numpy(), pl.Series(days).str.to_date()):
        found = geo.group_of(["China"] * 3, source=INCOME, as_of=as_of)
        assert list(found) == [LOWER, LOWER, UPPER]


DAYS = ["2010-01-01", "2020-01-01", "2010-01-01"]


@pytest.mark.parametrize(
    "as_of",
    [
        DAYS,
        [date.fromisoformat(day) for day in DAYS],
        pd.Series(DAYS, index=[5, 6, 7]),
        pd.Series(pd.to_datetime(DAYS)),
        # The day is that of the local time, which is not the day in UTC.
        pd.Series(pd.to_datetime(DAYS).tz_localize("Asia/Tokyo")),
        tuple(DAYS),
        pl.Series(DAYS).str.to_date(),
        np.array(DAYS, dtype="datetime64[ns]"),
    ],
)
def test_a_column_of_dates(geo, as_of):
    values = ["Kenya", "Kenya", "France"]
    expected = ["Low income", LOWER, HIGH]
    assert geo.group_of(values, source=INCOME, as_of=as_of) == expected
    index = as_of.index if isinstance(as_of, pd.Series) else None
    column = pd.Series(values, index=index)
    assert geo.group_of(column, source=INCOME, as_of=as_of).tolist() == expected


def test_a_date_column_with_another_index_is_refused(geo):
    values = pd.Series(["Kenya", "Kenya", "France"])
    as_of = pd.Series(DAYS).sort_values()
    with pytest.raises(ValueError, match="as_of"):
        geo.group_of(values, source=INCOME, as_of=as_of)


def _in_shapes(values: list[Any]) -> list[Any]:
    return [
        values,
        tuple(values),
        pd.Series(values, dtype=object),
        pd.Series(values, dtype="str"),
        pd.Series(values, dtype="string[pyarrow]"),
        pd.Series(values, dtype=pd.ArrowDtype(pa.large_string())),
        pd.Series(
            pa.array(values).dictionary_encode(),
            dtype=pd.ArrowDtype(pa.dictionary(pa.int32(), pa.string())),
        ),
        # The categories are in another order than the rows, and one has no row.
        pd.Series(pd.Categorical(values, ["Nowhere", *sorted({*values} - {None})])),
        np.array(values, dtype=object),
        pl.Series(values),
        pl.Series(values, dtype=pl.Categorical),
    ]


@pytest.mark.parametrize("chunk", [3, 32_768])
def test_every_shape_gives_the_same_answers_and_warning(geo, monkeypatch, chunk):
    monkeypatch.setattr(group_columns, "_CHUNK", chunk)
    texts = ["Kenya", "Zzyzx", None, "France", "Congo", "YUG", "Venezuela", "Frnace"]
    more = ["Kenya", "SUN", "Aruba", "Zzyzx", "Atlantis", "Yugoslavia", "Taiwan", ""]
    values = [*texts, *more, *texts[::-1], "Qwxzy", "Vvbnk"]
    days = [f"{year}-07-01" for year in range(1984, 2010)]
    # The day before a change, the day of it, and rows without a date.
    days[3:9] = ["1990-06-30", "1993-07-01", "1993-06-30", None, "2010-01-01", None]
    stamps = pd.Series(pd.to_datetime(days)) + pd.Timedelta("23:59:59")
    dates = [
        days,
        [None if day is None else date.fromisoformat(day) for day in days],
        pd.Series(days),
        pd.Series(days, dtype=object),
        pd.Series(days, dtype="category"),
        stamps,
        stamps.astype("datetime64[ns]"),
        stamps.dt.tz_localize("America/New_York"),
        stamps.dt.date,
        stamps.to_numpy(),
        pd.Series(days, dtype=pd.ArrowDtype(pa.string())),
        pd.Series(stamps.dt.date, dtype=pd.ArrowDtype(pa.date32())),
        pl.Series(days).str.to_date(),
        pl.Series(stamps.to_numpy()).dt.replace_time_zone("Asia/Tokyo"),
    ]

    def ask(call) -> tuple[list[Any], str]:
        with pytest.warns(UserWarning) as caught:
            answers = call()
        if isinstance(answers, pd.Series):
            answers = answers.astype(object).where(answers.notna(), None)
        return list(answers), str(caught.pop(UserWarning).message)

    for group in map(geo.group, ("EU", "Europe", "Upper middle income")):
        [first, *others] = [
            ask(lambda c=column, g=group: g.contains(c))
            for column in _in_shapes(values)
        ]
        assert others == [first] * len(others)
    [first, *others] = [
        ask(lambda c=column, d=day: geo.group_of(c, source=INCOME, as_of=d))
        for column in _in_shapes(values)
        for day in dates
    ]
    assert others == [first] * len(others)
    assert first[0] == [
        None
        if day is None or value is None or day < "1988-07-01"
        else _quiet(geo.group_of, value, source=INCOME, as_of=day)
        for value, day in zip(values, days, strict=True)
    ]


def _quiet(call, *args, **options) -> Any:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return call(*args, **options)


@pytest.mark.parametrize(
    "values", [[250, 250.0, 840], [True, 1], [1, True], [250, "250", None]]
)
def test_numbers_of_several_types(geo, values):
    """True is equal to 1 and is no code, so the shape must not hide it."""
    shapes = [values, pd.Series(values, dtype=object), np.array(values, dtype=object)]
    for column in shapes:
        if any(one is True for one in values):
            with pytest.raises(TypeError):
                geo.group("EU").contains(column, from_system="iso_numeric")
        else:
            inside = geo.group("EU").contains(column, from_system="iso_numeric")
            assert list(inside) == [str(one)[:3] == "250" for one in values]


def test_a_number_and_its_text_are_one_country(geo):
    column = pd.Series(pd.Categorical([862, "862", "404"], [862, "862", "404"]))
    with pytest.warns(UserWarning, match="2 rows for countries .*: '862'"):
        found = geo.group_of(
            column, source=INCOME, as_of=["2024-01-01"] * 3, from_system="iso_numeric"
        )
    assert found.isna().tolist() == [True, True, False]
    assert found.iloc[2] == LOWER


def test_a_category_without_rows_is_not_read(geo, matched):
    column = pd.Series(["Kenya", None], dtype=pd.CategoricalDtype(["Zzyzx", "Kenya"]))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert geo.group("Africa").contains(column).tolist() == [True, False]
    assert not any("Zzyzx" in texts for texts in matched)


def test_timestamps_are_not_read_one_by_one(geo, monkeypatch):
    def refuse(value):
        raise AssertionError(value)

    monkeypatch.setattr(group_columns, "read_date", refuse)
    times = pd.Series(pd.date_range("2010-01-01", periods=1000, freq="s"))
    for as_of in (times, times.to_numpy(), pl.Series(times)):
        found = geo.group_of(["Kenya"] * 1000, source=INCOME, as_of=as_of)
        assert set(found) == {"Low income"}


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

    # A list with one edition says nothing about earlier dates.
    source = "World Bank regions"
    with pytest.warns(UserWarning) as caught:
        found = geo.group_of(["Kenya"] * 2, source=source, as_of=["2015-01-01", None])
    assert found == [None, None]
    assert "Leave out as_of" in _message(caught)
    with pytest.raises(GroupCoverageError) as error:
        geo.group_of("Kenya", source=source, as_of="2015-01-01")
    assert "leave out as_of" in str(error.value.hint)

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


# A small catalogue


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
        "reuse": "open",
        "partition": True,
        "fixed": True,
        "code_system": "oecd:dotstat",
        "groups": [
            {
                "id": "groups/Club.East",
                "name": "East",
                "members": "0 1 2",
            },
            {"id": "groups/Club.West", "name": "West", "members": "3"},
        ],
    }
    members = [
        "country/KEN",
        "EastAfricanCommunity||||EAC",
        "|||Lake|LAKE",
        "country/GHA",
        "EastAfricanCommunity||2010-01-01",
    ]
    dated: dict[str, Any] = {
        **{k: published[k] for k in ("publisher", "read", "url", "licence", "reuse")},
        "id": "Club.Bloc",
        "name": "Blocs",
        "groups": [
            {"id": "groups/Club.Bloc", "name": "Bloc", "members": "4"},
        ],
    }
    payload = json.dumps(
        {
            "publishers": [{"name": "Club"}],
            "lists": [published, dated],
            "names": {"east": "0", "west": "1", "bloc": "2"},
            "members": members,
        }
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
