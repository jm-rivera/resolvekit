"""``group()`` and ``groups()`` on the shipped groups and on a user's own data."""

from __future__ import annotations

import shutil
import sqlite3
import warnings
from collections.abc import Iterator
from contextlib import closing
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

import resolvekit as rk
from resolvekit import (
    AmbiguousGroupError,
    AmbiguousResolutionError,
    EntityNotFoundError,
    GroupCoverageError,
    GroupList,
    GroupNotFoundError,
    OutputMissingError,
    Resolver,
    ResolverError,
    UnknownCodeSystemError,
    UnknownGroupSourceError,
)
from resolvekit.core.module_registry import get_module_path

GEO = ["geo.countries", "geo.regions", "geo.continental_unions"]
G7 = ["CAN", "DEU", "FRA", "GBR", "ITA", "JPN", "USA"]


@pytest.fixture(scope="module")
def geo() -> Iterator[Resolver]:
    with Resolver.from_modules(module_ids=GEO, warm=False) as resolver:
        yield resolver


# --- Finding a group ---------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "source", "group_id"),
    [
        ("EU", None, "EuropeanUnion"),
        ("EuropeanUnion", None, "EuropeanUnion"),
        ("groups/NATO", None, "groups/NATO"),
        # Stored in the packs, and no name in the catalogue.
        ("european union (EU)", None, "EuropeanUnion"),
        ("Africa", None, "groups/UN.M49.Africa"),
        ("Africa", "OECD", "groups/OECD.DAC.Region.Africa"),
        ("High income", "World Bank income groups", "groups/WB.IncomeGroup.High"),
    ],
)
def test_a_group_is_found_by_name_id_or_stored_name(geo, name, source, group_id):
    assert geo.group(name, source=source).id == group_id


def test_names_are_never_corrected(geo):
    # resolve() accepts the misspelt name.
    assert geo.resolve_id("Comonwealth of Nations") == "groups/Commonwealth"
    with pytest.raises(GroupNotFoundError) as caught:
        geo.group("Comonwealth of Nations")
    assert "Commonwealth of Nations" in caught.value.suggestions


@pytest.mark.parametrize("name", ["ZZZNOTAGROUP99999", "groups/NoSuchGroup", "Kenya"])
def test_what_is_no_group_is_not_found(geo, name):
    for lookup in (geo.group, geo.groups):
        with pytest.raises(GroupNotFoundError):
            lookup(name)


def test_every_printed_call_opens_its_group(geo):
    everything = [*geo.groups(), *geo.groups("EU", as_of="2019-01-01")]
    assert {"EuropeanUnion", "groups/NATO", "groups/OECD", "groups/G7"} <= {
        group.id for group in everything
    }
    for group in everything:
        call = group._index.call(group._definition, as_of=group.as_of)
        assert eval(call, {"group": geo.group}) == group
        assert geo.group(group.id, as_of=group.as_of) == group


# --- Members -----------------------------------------------------------------


@pytest.mark.parametrize("as_of", [date(2020, 1, 31), "2020-01-31"])
def test_members_follow_the_date(geo, as_of):
    before = geo.group("EU", as_of=as_of)
    assert "country/GBR" in before.members()
    assert len(before.countries()) == 28
    assert before.as_of == date(2020, 1, 31)

    after = geo.group("EU", as_of="2020-02-01").countries()
    assert "country/GBR" not in after
    assert len(after) == 27
    assert "country/HRV" not in geo.group("EU", as_of="2010-01-01").countries()


def test_history_has_every_period_whatever_the_date(geo):
    history = geo.group("EU").history(to="iso3")
    assert ("GBR", date(1973, 1, 1), date(2020, 2, 1)) in history
    assert ("HRV", date(2013, 7, 1), None) in history
    assert history == geo.group("EU", as_of="1960-01-01").history(to="iso3")
    table = pd.DataFrame(history)
    assert list(table.columns) == ["member", "valid_from", "valid_until"]

    # Aruba left the high-income group and came back.
    income = geo.group("High income", source="World Bank").history()
    aruba = [(start, end) for member, start, end in income if member == "country/ABW"]
    assert aruba == [(None, date(1992, 7, 1)), (date(1995, 7, 1), None)]
    assert sorted(set(income)) == income
    first_days = [start or date.min for _, start, _ in income]
    assert first_days == sorted(first_days)


def test_codes_and_names(geo):
    group = geo.group("G7")
    assert group.countries(to="iso3") == G7
    assert group.members(to="iso3") == G7
    assert group.countries() == [f"country/{code}" for code in G7]
    assert group.countries(to="name")[:2] == ["Canada", "Germany"]
    for read in (group.countries, group.members, group.history):
        with pytest.raises(UnknownCodeSystemError) as caught:
            read(to="fips")
        assert caught.value.system == "fips"
        assert "iso2" in caught.value.available


@pytest.mark.parametrize("name", ["EU27", "EU28", "EU15", "G8", "BRIC"])
def test_a_frozen_group_ignores_the_date_with_a_warning(geo, name):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        expected = geo.group(name).countries()
    assert expected
    for as_of in (date(2000, 1, 1), date(2018, 6, 1), date(2050, 1, 1)):
        with pytest.warns(UserWarning) as caught:
            group = geo.group(name, as_of=as_of)
        assert [warning.filename for warning in caught] == [__file__]
        assert group.countries() == expected
        assert group.as_of is None


def test_frozen_groups_keep_who_was_a_member(geo):
    union = geo.group("EU28").countries(to="iso3")
    assert len(union) == 28
    assert "GBR" in union
    assert len(geo.group("G8").members()) == 8
    assert "country/RUS" in geo.group("G8").members()


def test_a_date_before_the_list_raises_with_its_first_date(geo):
    for lookup in (geo.group, geo.groups):
        with pytest.raises(GroupCoverageError) as caught:
            lookup("EU", as_of="1957-12-31")
        assert caught.value.history_from == date(1958, 1, 1)


def test_lines_that_are_no_country(geo):
    africa = geo.group("Africa", source="OECD")
    countries, members = africa.countries(), africa.members()
    lines = members[len(countries) :]
    assert members[: len(countries)] == countries
    assert "geo.region/oecd:298" in lines
    assert not any(line.startswith("country/") for line in lines)
    assert "country/COG" in countries

    assert len(africa.countries(to="iso3")) == len(countries)
    with pytest.raises(OutputMissingError) as caught:
        africa.members(to="iso3")
    assert caught.value.entity_id in lines
    assert len(africa.members(to="name")) == len(members)

    # A line that no pack has keeps the publisher's code and name.
    asia = geo.group("Asia", source="OECD")
    assert "INDUS" in asia.members()
    assert "Indus Basin" in asia.members(to="name")


def test_countries_without_the_code_are_left_out_with_a_warning(geo):
    group = geo.group("G7")
    with pytest.warns(UserWarning) as caught:
        codes = group.countries(to="oecd:recipient")
    assert codes == []
    assert [warning.filename for warning in caught] == [__file__]


def test_a_resolver_without_countries_says_so():
    with Resolver.from_modules(
        module_ids=["geo.continental_unions"], warm=False
    ) as resolver:
        group = resolver.group("EU")
        assert "country/FRA" in group.members()
        with pytest.raises(ResolverError):
            group.countries()


# --- Lists of groups ---------------------------------------------------------


def test_groups_by_name_source_and_member(geo):
    africa = geo.groups("Africa")
    assert isinstance(africa, GroupList)
    # The default comes first.
    assert africa[0] == geo.group("Africa")
    assert geo.group("Africa", source="OECD") in africa

    income = geo.groups(source="World Bank income groups")
    assert {group.code for group in income} >= {"HIC", "LIC"}
    assert [group.code for group in geo.groups(member="GBR", source="WB.IncomeGroup")]

    def ids(member, **options):
        return {group.id for group in geo.groups(member=member, **options)}

    # By name, by ISO code, by ID and by numeric code.
    assert (
        ids("United States") == ids("USA") == ids("country/USA") == ids(840)  # type: ignore[arg-type]
    )
    assert "groups/NATO" in ids("USA")
    assert "EuropeanUnion" not in ids("USA")
    assert "groups/AU" in ids("Nigeria")
    assert len(geo.groups("NATO", member="Kenya")) == 0
    with pytest.raises(UnknownGroupSourceError):
        geo.groups(source="Nobody")
    with pytest.raises(EntityNotFoundError):
        geo.groups(member="Zzzz")
    with pytest.raises(AmbiguousResolutionError):
        geo.groups(member="Congo")


def test_the_groups_of_a_member_depend_on_the_date(geo):
    now = {group.id for group in geo.groups(member="United Kingdom")}
    with pytest.warns(UserWarning):  # Lists that do not go back to 2019.
        then = {
            group.id
            for group in geo.groups(member="United Kingdom", as_of="2019-01-01")
        }
    assert "EuropeanUnion" in then - now
    # A frozen group has no dates, and this list was first read later.
    assert "groups/EU28" in now & then
    assert "groups/UN.M49.Europe" in now - then


def test_printed_forms(geo):
    union = geo.group("EU", as_of="2018-01-01")
    assert "28 countries" in repr(union)
    assert "2018-01-01" in repr(union)
    for text in (repr(union), union.citation):
        assert "European Union" in text
        assert union.edition in text
    assert union.url in union.citation

    # FAO states no edition, and its list was read from another organization's copy.
    copy = geo.group("Africa", source="FAO Regions")
    read = f"read {copy._definition.list.read:%B %Y}"
    assert copy.edition is None
    assert "(FAO Regions, as given by Our World in Data): " in copy.citation
    for text in (repr(copy), repr(geo.groups("Africa")), repr(geo.groups())):
        assert read in text

    assert 'groups("Africa")' in repr(geo.group("Africa"))
    table = geo.groups("Africa")
    assert 'group("Africa", source="OECD")' in repr(table)
    assert "source=&quot;OECD&quot;)" in table._repr_html_()

    # The whole list prints a line for each published list.
    everything = geo.groups()
    lines = repr(everything).splitlines()
    assert len(lines) < len(everything)
    assert sum(line.startswith("World Bank Income groups") for line in lines) == 1
    assert isinstance(everything[:2], GroupList)
    assert len(repr(everything[:2]).splitlines()) == 5


# --- Module level and removed names ------------------------------------------


def test_module_functions_outlive_the_default_resolver():
    group = rk.group("G7")
    (listed,) = rk.groups("G7")
    rk.reset()
    assert group.countries(to="iso3") == listed.countries(to="iso3") == G7

    with Resolver.from_modules(module_ids=GEO, warm=False) as resolver:
        bound = resolver.group("G7")
        with rk.override(resolver):
            assert rk.group("G7") == bound
    assert "G7" in repr(bound)
    assert len(bound.countries()) == 7
    for use in (lambda: bound.countries(to="iso3"), lambda: resolver.group("EU")):
        with pytest.raises(RuntimeError):
            use()


@pytest.mark.parametrize(
    ("name", "replacement"),
    [
        ("members_of", "group("),
        ("is_member", "contains("),
        ("known_groups", "groups()"),
    ],
)
def test_removed_methods_name_their_replacement(geo, name, replacement):
    with pytest.raises(AttributeError) as caught:
        getattr(geo, name)
    assert replacement in str(caught.value)
    assert not hasattr(geo, name)
    assert not hasattr(geo, "never_a_method")


# --- The user's own groups ---------------------------------------------------


def _pack(tmp_path: Path, links: list[tuple[str, str, str | None, str | None]]) -> Path:
    """Write a custom pack with an alliance, two teams and ``member_of`` links."""
    records = [
        {"id": "alliance", "name": "Northern Alliance", "alias": "NA-1"},
        {"id": "nato", "name": "NATO", "alias": None},
        {"id": "red", "name": "Red Team", "alias": None},
        {"id": "blue", "name": "Blue Team", "alias": None},
    ]
    path = tmp_path / "teams"
    with Resolver.from_records(
        records,
        namespace="teams",
        id="id",
        name="name",
        aliases="alias",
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
    return path


def _open(path: Path) -> Resolver:
    return Resolver.from_datapacks(
        datapack_paths=[*(get_module_path(module) for module in GEO), path],
        warm=False,
    )


def test_links_in_your_own_data_make_a_group(tmp_path):
    path = _pack(
        tmp_path,
        [
            ("teams/red", "teams/alliance", None, "2020-01-01"),
            ("teams/blue", "teams/alliance", "2010-01-01", None),
            ("country/CAN", "teams/alliance", None, None),
        ],
    )
    with _open(path) as resolver:
        for name in ("Northern Alliance", "na-1", "teams/alliance"):
            assert resolver.group(name).members() == ["country/CAN", "teams/blue"]
        group = resolver.group("Northern Alliance", source="teams")
        assert group.countries() == ["country/CAN"]
        assert (group.publisher, group.list_name, group.edition) == (
            "teams",
            None,
            None,
        )
        assert "Northern Alliance" in group.citation
        old = resolver.group("Northern Alliance", as_of="2009-12-31")
        assert old.members() == ["country/CAN", "teams/red"]
        assert old.history() == [
            ("country/CAN", None, None),
            ("teams/red", None, date(2020, 1, 1)),
            ("teams/blue", date(2010, 1, 1), None),
        ]
        assert [e.entity_id for e in resolver.within(old)] == old.members()
        # The ID of your own group is a container for contained_in links alone.
        assert resolver.within("teams/alliance") == []

        assert group in resolver.groups()
        assert [g.id for g in resolver.groups(member="Blue Team")] == ["teams/alliance"]
        assert [g.id for g in resolver.groups(source="custom")] == ["teams/alliance"]
        # An entity that nothing belongs to is no group.
        with pytest.raises(GroupNotFoundError):
            resolver.group("Red Team")
        assert resolver.group("EU").countries() == rk.group("EU").countries()


def test_a_name_of_yours_and_of_a_publisher_is_ambiguous(tmp_path):
    path = _pack(tmp_path, [("teams/red", "teams/nato", None, None)])
    with _open(path) as resolver:
        with pytest.raises(AmbiguousGroupError) as caught:
            resolver.group("NATO")
        assert {choice[0] for choice in caught.value.choices} == {
            "groups/NATO",
            "teams/nato",
        }
        for call in caught.value.calls:
            assert call in str(caught.value)
        opened = {
            eval(call, {"group": resolver.group}).id for call in caught.value.calls
        }
        assert opened == {"groups/NATO", "teams/nato"}
        assert len(resolver.groups("NATO")) == 2


def test_links_to_a_shipped_group_add_members(tmp_path):
    path = _pack(
        tmp_path,
        [
            ("teams/red", "groups/NATO", None, None),
            ("teams/blue", "groups/NATO", None, "2020-01-01"),
            ("country/FRA", "groups/NATO", None, None),
        ],
    )
    shipped = rk.group("NATO").members()
    with _open(path) as resolver:
        assert resolver.group("NATO").members() == [*shipped, "teams/red"]
        history = resolver.group("NATO").history()
        assert ("teams/red", None, None) in history
        assert ("teams/blue", None, date(2020, 1, 1)) in history
        within = [record.entity_id for record in resolver.within("groups/NATO")]
        assert within == [*shipped, "teams/red"]
        assert len(resolver.groups()) == len(rk.groups())


def test_augmenting_a_member_keeps_the_groups(geo):
    with geo.augment(
        [{"iso3": "FRA", "alias": "France local alias"}],
        link_on=["iso3"],
        add_aliases=["alias"],
        cache=False,
    ) as augmented:
        assert augmented.resolve("France local alias").entity_id == "country/FRA"
        assert list(augmented.groups()) == list(geo.groups())
        assert "country/FRA" in augmented.group("EU").countries()


def test_members_come_from_every_pack(tmp_path):
    """Codes are read for members whichever pack holds them."""
    path = _pack(
        tmp_path,
        [
            ("country/USA", "teams/alliance", None, None),
            ("country/DEU", "teams/alliance", None, None),
        ],
    )
    with _open(path) as resolver:
        group = resolver.group("Northern Alliance")
        assert group.members(to="iso3") == ["DEU", "USA"]
        assert group.members(to="iso2") == ["DE", "US"]
        assert group.members(to="name") == ["Germany", "United States"]
