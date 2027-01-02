"""``group()`` and ``groups()`` on the shipped groups and on a user's own data."""

from __future__ import annotations

import gc
import shutil
import sqlite3
import warnings
import weakref
from collections.abc import Iterator
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import numpy as np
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
    GroupTermsWarning,
    OutputMissingError,
    ResolutionContext,
    ResolutionError,
    Resolver,
    ResolverError,
    UnknownGroupSourceError,
    UnknownOutputError,
)
from resolvekit._core.api import cache
from resolvekit._core.engine import MultiPackRunner, loaded_groups
from resolvekit._core.groups import lookup as group_lookup
from resolvekit._core.model import ResolutionStatus
from resolvekit._core.module_registry import get_module_path
from resolvekit._core.store import EntityStore
from resolvekit._core.store.sqlite import SQLiteEntityStore
from resolvekit._packs.geo import GeoPack
from tests.conftest import MockEntityStore

GEO = ["geo.countries", "geo.regions", "geo.continental_unions"]
G7 = ["CAN", "DEU", "FRA", "GBR", "ITA", "JPN", "USA"]


@pytest.fixture(scope="module")
def geo() -> Iterator[Resolver]:
    with Resolver.from_modules(module_ids=GEO, warm=False) as resolver:
        yield resolver


# Finding a group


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
        ("the EU", None, "EuropeanUnion"),
        ("ASEAN members", None, "groups/ASEAN"),
        ("Member States of the African Union", None, "groups/AU"),
        ("the OECD countries", None, "groups/OECD"),
        ("G 7", None, "groups/G7"),
        # Stored in the packs only.
        ("the European Union (EU)", None, "EuropeanUnion"),
        ("the G 20 countries", None, "groups/G20"),
        # "the" inside a name stays.
        (
            "Latin America and the Caribbean countries",
            "UN",
            "groups/UN.M49.LatinAmericaAndCaribbean",
        ),
        (
            "Organization of the Petroleum Exporting Countries members",
            None,
            "groups/OPEC",
        ),
        # Names with these words that are not the name of the group without them.
        ("Small states", "World Bank", "groups/WB.Aggregate.SST"),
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
    # The words around the name do not count.
    with pytest.raises(GroupNotFoundError) as caught:
        geo.group("member states of the ECOWASS")
    assert caught.value.suggestions[0] == geo.group("ECOWAS").name
    # They do when they belong to the name.
    with pytest.raises(GroupNotFoundError) as caught:
        geo.group("Smal states")
    assert caught.value.suggestions[0] == "Small states"


@pytest.mark.parametrize("name", ["ZZZNOTAGROUP99999", "groups/NoSuchGroup", "Kenya"])
def test_what_is_no_group_is_not_found(geo, name):
    for lookup in (geo.group, geo.groups):
        with pytest.raises(GroupNotFoundError):
            lookup(name)


@pytest.mark.filterwarnings("ignore::resolvekit.GroupTermsWarning")
def test_every_printed_call_opens_its_group(geo):
    everything = [*geo.groups(), *geo.groups("EU", as_of="2019-01-01")]
    assert {"EuropeanUnion", "groups/NATO", "groups/OECD", "groups/G7"} <= {
        group.id for group in everything
    }
    for group in everything:
        call = group._index.call(group._definition, as_of=group.as_of)
        assert eval(call, {"group": geo.group}) == group
        assert geo.group(group.id, as_of=group.as_of) == group


# Members


@pytest.mark.parametrize(
    "as_of", [date(2020, 1, 31), "2020-01-31", np.datetime64("2020-01-31")]
)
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

    # A day before the first date of the list is kept, and the list does not go further back.
    opec = geo.group("OPEC").history(to="iso3")
    assert ("SAU", date(1960, 9, 14), None) in opec
    with pytest.raises(GroupCoverageError):
        geo.group("OPEC", as_of="1961-01-01")
    assert all(start for _, start, _ in geo.group("African Union").history())

    # Aruba left the high-income group and came back.
    income = geo.group("High income", source="World Bank").history()
    aruba = [(start, end) for member, start, end in income if member == "country/ABW"]
    assert aruba == [(None, date(1992, 7, 1)), (date(1995, 7, 1), None)]
    assert len(set(income)) == len(income)
    first_days = [start or date.min for _, start, _ in income]
    assert first_days == sorted(first_days)


def test_small_islands_have_an_open_list(geo):
    with pytest.warns(GroupTermsWarning):
        default = geo.group("SIDS")
    assert (default.id, default.reuse) == ("groups/UN.SIDS", "restricted")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        ohrlls = geo.group("Small Island Developing States", source="UN-OHRLLS")
    assert ohrlls.reuse == "open"
    here, there = (set(one.countries(to="iso3")) for one in (default, ohrlls))
    assert here - there == {"BES"}
    assert there - here == {"BMU", "CYM", "GLP", "MTQ", "TCA"}


def test_codes_and_names(geo):
    group = geo.group("G7")
    assert group.countries(to="iso3") == G7
    assert group.members(to="iso3") == G7
    assert group.countries() == [f"country/{code}" for code in G7]
    assert group.countries(to="name")[:2] == ["Canada", "Germany"]
    for read in (group.countries, group.members, group.history):
        with pytest.raises(UnknownOutputError) as caught:
            read(to="fips")
        assert caught.value.token == "fips"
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


# Lists of groups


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

    # By name, by ISO code and by ID.
    assert ids("United States") == ids("USA") == ids("country/USA")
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


@pytest.mark.filterwarnings("error::UserWarning")
def test_groups_by_the_terms_of_their_source(geo):
    everything = geo.groups()
    by_terms = {
        reuse: geo.groups(reuse=reuse) for reuse in ("open", "restricted", "unstated")
    }
    for reuse, found in by_terms.items():
        assert [one.id for one in found] == [
            one.id for one in everything if one.reuse == reuse
        ]
        assert reuse in repr(found)
        assert f">{reuse}<" in found._repr_html_()
    assert sum(map(len, by_terms.values())) == len(everything)
    assert geo.groups("NATO", reuse="open")[0] == geo.group("NATO")
    assert rk.groups(member="Kenya", reuse="open")

    # What was asked for by name or source is named when it is left out.
    for name, source in (("Sub-Saharan Africa", None), (None, "IMF")):
        with pytest.warns(UserWarning, match="IMF .*terms") as caught:
            found = geo.groups(name, source=source, reuse="open")
        assert len(caught) == 1
        assert {one.reuse for one in found} <= {"open"}
        assert bool(found) is (source is None)
    # Kenya is in no IMF group of that name, so nothing is left out.
    assert (
        len(geo.groups("Emerging and Developing Asia", member="Kenya", reuse="open"))
        == 0
    )
    with pytest.raises(ValueError, match="'unstated'"):
        geo.groups(reuse="free")

    # One line for each list, whatever the number of its groups.
    found = geo.groups(source="World Bank", reuse="open")
    lines = found.citation.splitlines()
    assert 1 < len(lines) == len({one.list_name for one in found}) < len(found)
    assert all(line.endswith("Licence: CC BY 4.0.") for line in lines)


# The terms of the IMF and the WHO restrict use. The G24 states none.
IMF, G24, WHO = "groups/IMF.Region.SSA", "groups/G24", "groups/WHO.Region.AFR"


def _asked(parent: str | list[str]) -> ResolutionContext:
    parents = [parent] if isinstance(parent, str) else parent
    return ResolutionContext(parent_ids=parents)


# Each call takes a resolver, or the package itself, and an ID or a name of a group.
PARENT_CALLS = {
    "resolve": lambda r, name: r.resolve("Kenya", context=_asked(name)),
    "resolve_id": lambda r, name: r.resolve_id("Kenya", context=_asked(name)),
    "to": lambda r, name: r.to("iso3").resolve("Kenya", context=_asked(name)),
    "bulk": lambda r, name: r.bulk(
        values=["Kenya", "Ghana", "Kenya", None], to="iso3", context=_asked(name)
    ),
    "bulk with a column": lambda r, name: r.bulk(
        values=["Kenya", "Ghana"],
        to="iso3",
        context={"parent_ids": pd.Series([[name], [name, "groups/NATO"]])},
    ),
    "parse": lambda r, name: r.parse("From Kenya to Ghana", context=_asked(name)),
    "parse_bulk": lambda r, name: r.parse_bulk(
        values=["Kenya", "Ghana"], context=_asked(name)
    ),
    "snap": lambda r, name: r.snap(
        query="Kenya", candidates=["Kenya", "Ghana"], context=_asked(name)
    ),
}
TERMS_CALLS = {
    "group": lambda r, name: r.group(name).contains("Kenya"),
    **PARENT_CALLS,
}


@pytest.mark.parametrize("call", TERMS_CALLS.values(), ids=TERMS_CALLS)
def test_each_call_that_uses_a_list_with_terms_warns_once(geo, call):
    terms = geo.groups(IMF)[0].licence
    with rk.override(geo):
        # The second round is answered from the caches of the resolver.
        for used in (geo, rk, geo, rk):
            with pytest.warns(GroupTermsWarning) as caught:
                call(used, IMF)
            [warning] = caught
            assert warning.filename == __file__
            assert str(warning.message).startswith(f"IMF Regions: {terms}. ")
    with pytest.warns(GroupTermsWarning, match="G24 Members: the source states no"):
        call(geo, G24)

    with warnings.catch_warnings():
        warnings.simplefilter("error", GroupTermsWarning)
        for _ in range(2):
            with pytest.raises(GroupTermsWarning):
                call(geo, IMF)
        # A list that is open. The packs hold a place with the second name.
        call(geo, "groups/UN.M49.Africa")
        call(geo, "Africa")
        warnings.simplefilter("ignore", GroupTermsWarning)
        warnings.simplefilter("error", UserWarning, append=True)
        call(geo, IMF)


def test_group_of_and_within_warn_about_the_terms(geo):
    with rk.override(geo):
        for call in (
            lambda: geo.group_of(["Kenya", "Ghana"], source="IMF Regions"),
            lambda: rk.group_of("Kenya", source="IMF Regions"),
            lambda: geo.within(IMF),
            lambda: geo.within(IMF, to="iso3"),
            # The group itself was opened without a warning.
            lambda: geo.within(geo.groups(IMF)[0]),
            lambda: geo.diagnostics.search("Kenya", context=_asked(IMF)),
        ):
            for _ in range(2):
                with pytest.warns(GroupTermsWarning, match=r"^IMF Regions: ") as caught:
                    call()
                assert [warning.filename for warning in caught] == [__file__]


def test_one_warning_names_every_list_of_a_call(geo):
    both = [IMF, WHO, "groups/IMF.Region.Europe", "groups/NATO"]
    column = {"parent_ids": pd.Series([[one] for one in both])}
    for call in (
        lambda: geo.resolve("Kenya", context=_asked(both)),
        lambda: geo.bulk(values=["Kenya"] * 4, context=column),
    ):
        with pytest.warns(GroupTermsWarning) as caught:
            call()
        [warning] = caught
        text = str(warning.message)
        assert text.count("IMF Regions: ") == text.count("WHO Regions: ") == 1
        assert "NATO" not in text


@pytest.mark.filterwarnings("error::UserWarning")
def test_what_uses_no_list_with_terms_is_silent(geo, tmp_path):
    [group] = geo.groups(IMF)
    assert group.contains(["Kenya", "France"]) == [True, False]
    assert group.countries(to="iso3")
    # Nothing is looked up for these.
    assert geo.bulk(values=[None, " "], to="iso3", context=_asked(IMF)) == [None, None]
    assert geo.snap(query="Kenya", candidates=[], context=_asked(IMF)) is None
    with _open(_pack(tmp_path, [CANADA_IN_ALLIANCE])) as resolver:
        resolver.group("Northern Alliance")
        resolver.group_of("Canada", source="teams")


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


@pytest.mark.filterwarnings("ignore::resolvekit.GroupTermsWarning")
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

    # The terms are shown where a source does not allow any use.
    assert (union.reuse, union.read_on) == ("open", union._definition.list.read)
    assert union.licence not in repr(union)
    limited = geo.group("Sub-Saharan Africa", source="IMF")
    assert f"restricted: {limited.licence}" in repr(limited)
    assert "unstated" in repr(geo.group("G24"))
    for group in (union, limited):
        assert group.citation.endswith(f"Licence: {group.licence}.")

    # The whole list prints a line for each published list.
    everything = geo.groups()
    lines = repr(everything).splitlines()
    assert len(lines) < len(everything)
    assert sum(line.startswith("World Bank Income groups") for line in lines) == 1
    assert isinstance(everything[:2], GroupList)
    assert len(repr(everything[:2]).splitlines()) == 5


# Module level and removed names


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
        # The European Union is a member of the G20 and has no ISO code.
        ("members_of", 'group("G20").countries(to="iso3")'),
        ("is_member", 'group("G20").contains("France")'),
        ("known_groups", "groups()"),
    ],
)
def test_removed_methods_name_their_replacement(geo, name, replacement):
    with pytest.raises(AttributeError) as caught:
        getattr(geo, name)
    assert replacement in str(caught.value)
    assert eval(replacement, {"group": geo.group, "groups": geo.groups})
    assert not hasattr(geo, name)
    assert not hasattr(geo, "never_a_method")


# The user's own groups


def _pack(
    tmp_path: Path,
    links: list[tuple[str, str, str | None, str | None]],
    *,
    name: str = "teams",
) -> Path:
    """Write a custom pack with an alliance, two teams and ``member_of`` links."""
    records = [
        {"id": "alliance", "name": "Northern Alliance", "alias": "NA-1"},
        {"id": "nato", "name": "NATO", "alias": None},
        {"id": "asean", "name": "ASEAN", "alias": None},
        {"id": "commonwealth", "name": "The Commonwealth", "alias": None},
        {"id": "red", "name": "Red Team", "alias": None},
        {"id": "blue", "name": "Blue Team", "alias": None},
    ]
    path = tmp_path / name
    with Resolver.from_records(
        records,
        namespace=name,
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

        assert group in resolver.groups()
        assert [g.id for g in resolver.groups(member="Blue Team")] == ["teams/alliance"]
        assert [g.id for g in resolver.groups(source="custom")] == ["teams/alliance"]
        # An entity that nothing belongs to is no group.
        with pytest.raises(GroupNotFoundError):
            resolver.group("Red Team")
        assert resolver.group("EU").countries() == rk.group("EU").countries()

    # A pack can have the name of a publisher, which keeps its other names.
    path = _pack(tmp_path, [("country/CAN", "OECD/alliance", None, None)], name="OECD")
    with _open(path) as resolver:
        found = {
            source: {group.id for group in resolver.groups(source=source)}
            for source in (
                "OECD",
                "Organisation for Economic Co-operation and Development",
            )
        }
    shipped = {group.id for group in rk.groups(source="OECD")}
    assert [*found.values()] == [shipped | {"OECD/alliance"}] * 2


CANADA_IN_ALLIANCE = ("country/CAN", "teams/alliance", "2010-01-01", None)


@pytest.mark.filterwarnings("error::UserWarning")
@pytest.mark.parametrize(
    ("links", "containers", "inside", "outside"),
    [
        pytest.param(
            [CANADA_IN_ALLIANCE],
            ["teams/alliance", "Northern Alliance"],
            "Canada",
            "France",
            id="own group",
        ),
        pytest.param(
            [("country/CAN", "clubs/unnamed", None, None)],
            ["clubs/unnamed"],
            "Canada",
            "France",
            id="own group without a record",
        ),
        pytest.param(
            [("country/CAN", "groups/AU", None, None)],
            ["groups/AU", "African Union", "Union africaine"],
            "Canada",
            "Germany",
            id="published group",
        ),
        pytest.param(
            [("country/CAN", "country/FRA", None, None)],
            ["country/FRA"],
            "French Polynesia",
            "Germany",
            id="place that is also a group",
        ),
    ],
)
def test_group_within_and_parent_ids_agree(
    tmp_path, links, containers, inside, outside
):
    """The links sit in a pack that is not the one of the countries."""
    with _open(_pack(tmp_path, links)) as resolver:
        for container in containers:
            members = resolver.group(container).members()
            assert "country/CAN" in members
            within = {record.entity_id for record in resolver.within(container)}
            assert within.issuperset(members)
            scope = {"parent_ids": [container]}
            for name, found in (("Canada", True), (inside, True), (outside, False)):
                result = resolver.resolve(name, context=scope)
                assert (result.entity_id is not None) is found
                assert resolver.resolve(name).entity_id in within or not found


@pytest.mark.parametrize("on_error", ["raise", "null", "keep"])
def test_a_column_of_parents_is_checked_once_for_each_name(geo, tmp_path, on_error):
    links = [("country/FRA", "teams/alliance", "soon", None)]
    with _open(_pack(tmp_path, links)) as resolver:

        def ask(*parents, **context):
            values = ["Kenya", "Germany", "France", "Spain", "Italy", "Chad"]
            repeated = [[one] for one in (*parents, *[parents[-1]] * 6)][:6]
            return resolver.bulk(
                values=values,
                to="iso3",
                on_error=on_error,
                on_no_match="null",
                context={"parent_ids": pd.Series(repeated), **context},
            )

        # A later row raises the same error as the first row.
        for as_of in ({}, {"as_of": pd.Series(["2020-01-01"] * 6)}):
            for bad, error in (
                ("MENA", AmbiguousGroupError),
                ("Northern Alliance", ValueError),
            ):
                for parents in ((bad,), ("Africa", bad), ("Africa", "EU", bad)):
                    with pytest.raises(error) as caught:
                        ask(*parents, **as_of)
                    assert not isinstance(caught.value, ResolutionError)

        for _ in range(2):  # Each call warns.
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                found = ask("Africa", "x/one", "EU", "x/two", "x/one")
            assert list(found) == ["KEN", None, "FRA", None, None, None]
            assert sorted(str(one.message)[-7:-1] for one in caught) == [
                "'x/one",
                "'x/two",
            ]

    types = [{"geo.country"}, {"geo.countri"}, {"geo.planet"}, {"geo.countri"}]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        geo.bulk(
            values=["Kenya", "Germany", "France", "Spain"],
            on_error=on_error,
            context={"entity_types": np.array(types, dtype=object)},
        )
    assert len(caught) == 2


def test_a_column_of_many_parents_leaves_little_behind():
    parents = pd.Series([[f"x/{number}"] for number in range(2000)])
    with Resolver.from_modules(module_ids=GEO, warm=False) as resolver:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            resolver.bulk(
                values=["Kenya"] * len(parents), context={"parent_ids": parents}
            )
        kept = [*vars(resolver).values(), *vars(resolver._runner.groups).values()]
        assert max(len(one) for one in kept if isinstance(one, dict)) < len(parents)


# The day of each exit that was entered ahead of time.
@pytest.mark.parametrize(
    ("group", "country", "left"),
    [
        ("groups/CIS", "MDA", date(2027, 4, 8)),
        ("groups/OECD.DAC.Recipients", "NRU", date(2027, 1, 1)),
        ("groups/OECD.DAC.IncomeGroup.UMIC", "NRU", date(2027, 1, 1)),
        ("groups/UN.LDC", "LAO", date(2026, 11, 24)),
        ("groups/UN.LDC", "SLB", date(2027, 12, 13)),
        ("groups/UN.LDC", "BGD", date(2029, 11, 24)),
        ("groups/UN.LDC", "NPL", date(2029, 11, 24)),
        ("groups/UN.LDC", "KHM", date(2029, 12, 19)),
        ("groups/UN.LDC", "SEN", date(2029, 12, 19)),
    ],
)
def test_scheduled_exits(geo, group, country, left):
    before = geo.group(group, as_of=left - timedelta(days=1)).countries(to="iso3")
    after = geo.group(group, as_of=left).countries(to="iso3")
    assert country in before
    assert country not in after


def test_a_country_hint_means_the_place_and_no_group(tmp_path):
    links = [("country/CAN", "country/FRA", None, None)]
    with _open(_pack(tmp_path, links)) as resolver:
        assert resolver.resolve("Canada", context={"country": "FR"}).entity_id is None


def test_a_column_of_yours_does_not_freeze_a_group(tmp_path):
    link = ("country/CAN", "teams/alliance", None, "2020-01-01")
    path = _pack(tmp_path, [link])
    with closing(sqlite3.connect(path / "entities.sqlite")) as db, db:
        db.execute(
            """UPDATE entities SET attrs_json = '{"snapshot": true}'"""
            " WHERE entity_id = 'teams/alliance'"
        )
    with _open(path) as resolver:
        for as_of, members in (("2019-01-01", ["country/CAN"]), ("2025-01-01", [])):
            group = resolver.group("Northern Alliance", as_of=as_of)
            assert group.members() == members


def test_a_stored_name_of_two_groups_is_ambiguous(tmp_path):
    """Records of yours give two published groups a name that neither has."""
    path = _pack(tmp_path, [])
    with closing(sqlite3.connect(path / "entities.sqlite")) as db, db:
        tables = [
            table
            for (table,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
            if "entity_id" in [c[1] for c in db.execute(f"PRAGMA table_info({table})")]
        ]
        for table in tables:
            for old, new in (("teams/red", "groups/NATO"), ("teams/blue", "groups/AU")):
                db.execute(
                    f"UPDATE {table} SET entity_id = ? WHERE entity_id = ?", (new, old)
                )
        db.execute(
            "UPDATE names SET value = 'Zed Club', value_norm = 'zed club'"
            " WHERE entity_id IN ('groups/NATO', 'groups/AU')"
        )
    with _open(path) as resolver:
        for lookup in (resolver.group, resolver.groups):
            with pytest.raises(AmbiguousResolutionError) as caught:
                lookup("Zed Club")
            assert {one.entity_id for one in caught.value.candidates} == {
                "groups/NATO",
                "groups/AU",
            }


def test_a_member_that_cannot_be_looked_up_is_not_reported_as_unknown(geo, monkeypatch):
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    assert geo.groups(member="Kenya")  # The groups are read before the store fails.
    for read in ("lookup_code", "lookup_code_any"):
        monkeypatch.setattr(SQLiteEntityStore, read, fail)
    with pytest.raises(ResolutionError) as caught:
        geo.groups(member="ZZQ")
    assert caught.value.status == ResolutionStatus.ERROR


def test_your_own_group_contains_its_members_on_the_date(tmp_path):
    with _open(_pack(tmp_path, [CANADA_IN_ALLIANCE])) as resolver:
        for day, members in (("2009-12-31", []), ("2010-01-01", ["country/CAN"])):
            within = resolver.within("teams/alliance", as_of=day)
            assert [record.entity_id for record in within] == members
            result = resolver.resolve(
                "Canada", context={"parent_ids": ["teams/alliance"], "as_of": day}
            )
            assert [result.entity_id] == (members or [None])


def test_words_around_a_name_of_your_own_change_nothing(tmp_path):
    """Your record comes before the published group with its name."""
    path = _pack(tmp_path, [("country/KEN", "teams/asean", None, None)])
    with _open(path) as resolver:
        assert resolver.within("ASEAN", to="iso3") == ["KEN"]
        for text in ("the ASEAN", "ASEAN members", "countries in ASEAN"):
            assert resolver.within(text, to="iso3") == ["KEN"]
            scope = {"parent_ids": [text]}
            assert resolver.resolve_id("Kenya", context=scope) == "country/KEN"
            assert resolver.resolve_id("France", context=scope) is None


def test_your_own_name_can_start_with_the(tmp_path):
    path = _pack(tmp_path, [("country/KEN", "teams/commonwealth", None, None)])
    with _open(path) as resolver:
        for text in ("The Commonwealth", "the Commonwealth members"):
            assert resolver.within(text, to="iso3") == ["KEN"]
            assert resolver.group(text, source="teams").id == "teams/commonwealth"
    with closing(sqlite3.connect(path / "entities.sqlite")) as db, db:
        db.execute("UPDATE relations SET relation_type = 'contained_in'")
    with _open(path) as resolver:
        assert resolver.within("the Commonwealth members", to="iso3") == ["KEN"]


def test_an_area_does_not_contain_the_members_of_a_group_in_it(tmp_path):
    path = _pack(tmp_path, [CANADA_IN_ALLIANCE])
    with closing(sqlite3.connect(path / "entities.sqlite")) as db, db:
        db.executemany(
            "INSERT INTO relations (entity_id, relation_type, target_id)"
            " VALUES (?, 'contained_in', 'teams/red')",
            [("teams/alliance",), ("country/FRA",)],
        )
    with _open(path) as resolver:
        within = {record.entity_id for record in resolver.within("teams/red")}
        assert {"teams/alliance", "country/FRA"} <= within
        assert "country/CAN" not in within


def test_the_name_of_a_region_is_its_geography(geo):
    """Several publishers define "Sub-Saharan Africa", which has a record."""
    by_name = geo.within("Sub-Saharan Africa", to="iso3")
    assert by_name == geo.within("m49/202", to="iso3")
    # A group that no record stands for.
    assert set(geo.group("COMESA").countries()) <= {
        record.entity_id for record in geo.within("COMESA")
    }
    # The packs have two records of the G7.
    assert geo.within("G7") == geo.within("groups/G7")
    # Words around the name change nothing, for a region or a group.
    for text, name in [
        ("the G7 countries", "G7"),
        ("countries in Europe", "Europe"),
        ("the South Asia", "South Asia"),
    ]:
        assert geo.within(text) == geo.within(name) != []
        scope = {"parent_ids": [text]}
        for place in ("Kosovo", "India", "Italy"):
            assert geo.resolve_id(place, context=scope) == geo.resolve_id(
                place, context={"parent_ids": [name]}
            )
    # They stay around the name of a country, which would contain almost nothing.
    for text in ("US states", "countries in Kenya", "the America"):
        with pytest.raises(EntityNotFoundError):
            geo.within(text)
    # No record has this name, so it is the group that group() opens.
    name = "Latin America & Caribbean"
    assert set(geo.group(name).countries()) <= {
        record.entity_id for record in geo.within(name)
    }


def test_resolvers_do_not_share_groups(tmp_path, geo):
    """Packs can serve several resolvers, so nothing of one stays in them."""
    scope = {"parent_ids": ["groups/AU"]}
    path = _pack(tmp_path, [("country/FRA", "groups/AU", None, None)])
    resolver = _open(path)
    with resolver:
        assert resolver.resolve("France", context=scope).entity_id == "country/FRA"
        pack = resolver._runner._pack_definition("geo")
        other = MultiPackRunner(
            packs={"geo": pack},
            stores={"geo": geo._runner.store_for_domain("geo")},
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            shared = Resolver(runner=other, warm=False)
            assert shared.resolve("France", context=scope).entity_id != "country/FRA"
        assert resolver.resolve("France", context=scope).entity_id == "country/FRA"
    groups = weakref.ref(resolver._runner.groups)
    del resolver
    gc.collect()
    assert groups() is None


@pytest.mark.parametrize(
    "call",
    [
        lambda r: r.groups(),
        lambda r: r.group("AU"),
        lambda r: r.within("groups/AU"),
        lambda r: r.resolve("France", context={"parent_ids": ["groups/AU"]}),
    ],
    ids=["groups", "group", "within", "resolve"],
)
@pytest.mark.parametrize("period", [("2010-13", None), (None, "31/12/2010")])
def test_a_link_with_a_bad_date_is_named(tmp_path, call, period):
    path = _pack(tmp_path, [("country/FRA", "groups/AU", *period)])
    with _open(path) as resolver:
        with pytest.raises(ValueError) as caught:
            call(resolver)
        for text in ("country/FRA", "groups/AU", period[0] or period[1]):
            assert text in str(caught.value)


def test_a_link_with_a_bad_date_leaves_ordinary_places_alone(tmp_path):
    path = _pack(tmp_path, [("country/ITA", "teams/red", "2010-13", None)])
    with _open(path) as resolver:
        for context in ({"country": "FR"}, {"parent_ids": ["country/FRA"]}):
            result = resolver.resolve("French Polynesia", context=context)
            assert result.entity_id == "country/PYF"
        for name in ("France", "country/FRA"):
            assert resolver.within(name)


def test_a_link_with_a_bad_date_leaves_other_groups_alone(tmp_path):
    path = _pack(tmp_path, [("country/ITA", "teams/red", "31/01/2010", None)])
    with _open(path) as resolver:
        for name in ("EU", "Europe", "World"):
            assert resolver.group(name).contains(["France", "nowhere"])[0]
            assert "country/FRA" in {one.entity_id for one in resolver.within(name)}
            scope = {"parent_ids": [name]}
            result = resolver.resolve("France", context=scope)
            assert result.entity_id == "country/FRA"
        with pytest.raises(ValueError):
            resolver.within("Red Team")


def test_a_link_can_have_a_time(tmp_path):
    period = ("2010-01-31T00:00:00", "2012-01-31T12:00:00Z")
    path = _pack(tmp_path, [("country/ITA", "teams/red", *period)])
    with _open(path) as resolver:
        for day, held in (
            ("2010-01-30", False),
            ("2010-01-31", True),
            ("2012-01-30", True),
            ("2012-01-31", False),
        ):
            members = resolver.group("Red Team", as_of=day).members()
            assert members == ["country/ITA"] * held


def test_a_link_can_start_with_a_year_or_a_month(tmp_path):
    links = [
        ("country/FRA", "teams/red", "2010", "2015-07"),
        ("country/ITA", "teams/red", "2010-02", None),
    ]
    with _open(_pack(tmp_path, links)) as resolver:
        for day, count in {
            "2009-12-31": 0,
            "2010-01-01": 1,
            "2010-02-01": 2,
            "2015-07-01": 1,
        }.items():
            assert len(resolver.group("Red Team", as_of=day).members()) == count
            assert len(resolver.within("teams/red", as_of=day)) == count


def test_a_group_of_another_resolver_stays_its_own(tmp_path, geo):
    path = _pack(tmp_path, [("country/KEN", "groups/NATO", None, None)])
    with _open(path) as resolver, Resolver.from_modules(module_ids=GEO) as other:
        theirs = [record.entity_id for record in other.within(resolver.group("NATO"))]
        assert "country/KEN" in theirs
        shipped = other.group("NATO").members()
        within = other.within("groups/NATO", recursive=False)
        assert [e.entity_id for e in within] == shipped
        scope = {"parent_ids": ["groups/NATO"]}
        assert other.resolve("Kenya", context=scope).entity_id is None


def test_members_of_a_parent_group_are_those_of_the_day_of_the_call(monkeypatch):
    class Clock(date):
        day = date(2020, 1, 31)

        @classmethod
        def today(cls):
            return cls.day

    for module in (cache, loaded_groups, group_lookup):
        monkeypatch.setattr(module, "date", Clock)
    scope = {"parent_ids": ["EU"]}
    with Resolver.from_modules(module_ids=GEO) as resolver:
        found = resolver.resolve("United Kingdom", context=scope)
        assert found.entity_id == "country/GBR"
        Clock.day = date(2020, 2, 1)
        assert resolver.resolve("United Kingdom", context=scope).entity_id is None


def test_within_a_group_without_its_countries_warns():
    providers = Resolver.from_modules(module_ids=["org.institutions"])
    with providers as resolver, pytest.warns(UserWarning):
        assert resolver.within("groups/NATO") == []


def test_a_store_that_cannot_list_its_entities_has_no_groups_of_its_own(geo):
    class Unlisted(MockEntityStore):
        def all_entity_ids(self):
            return EntityStore.all_entity_ids(self)

    with Resolver(
        runner=MultiPackRunner(
            packs={"geo": GeoPack()},
            stores={"geo": Unlisted(entities={})},
        ),
        warm=False,
    ) as resolver:
        assert resolver.group("EU").members() == geo.group("EU").members()
        assert len(resolver.groups()) == len(geo.groups())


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
            ("country/KEN", "groups/G20", None, None),
        ],
    )
    shipped = rk.group("NATO").members()
    with _open(path) as resolver:
        # The publisher lists France, so that link adds nothing.
        for name, added in (("NATO", 1), ("G20", 1), ("EU", 0)):
            published, group = rk.group(name), resolver.group(name)
            assert len(group.members()) == len(published.members()) + added
            rest = group.citation.removeprefix(published.citation)
            assert ("adds 1 member" in rest) is bool(added)
            assert rest != group.citation
            size = repr(published).strip("<>").split(" | ")[2]
            assert size in repr(group)
            assert ("1 added by your data" in repr(group)) is bool(added)
            assert ("+ 1 yours" in repr(resolver.groups(name))) is bool(added)
        assert resolver.group("NATO").members() == [*shipped, "teams/red"]
        assert resolver.group("NATO").reuse == "open"
        history = resolver.group("NATO").history()
        assert ("teams/red", None, None) in history
        assert ("teams/blue", None, date(2020, 1, 1)) in history
        within = [
            record.entity_id
            for record in resolver.within("groups/NATO", recursive=False)
        ]
        assert within == [*shipped, "teams/red"]
        assert len(resolver.groups()) == len(rk.groups())
        nato = resolver.group("NATO")
    with _open(path) as again:
        assert again.group("NATO") == nato != rk.group("NATO")
        assert hash(again.group("NATO")) == hash(nato)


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


# A group as a parent


def test_a_link_that_puts_a_country_in_two_groups_of_a_list_is_named(tmp_path):
    income = "World Bank income groups"
    link = ("country/KEN", "groups/WB.IncomeGroup.High", None, None)
    with _open(_pack(tmp_path, [link])) as resolver:
        assert len(resolver.groups(member="Kenya", source=income)) == 2
        with pytest.raises(ValueError, match="Kenya"):
            resolver.group_of("Kenya", source=income)
    # A link that puts it in the same group again changes nothing.
    again = ("country/KEN", "groups/WB.IncomeGroup.LowerMiddle", "2020-01-01", None)
    (tmp_path / "again").mkdir()
    with _open(_pack(tmp_path / "again", [again])) as resolver:
        assert resolver.group_of("Kenya", source=income) == "Lower middle income"


@pytest.mark.parametrize("on_error", ["raise", "null", "keep"])
@pytest.mark.parametrize("order", [(0, 1, 2, 3), (3, 2, 1, 0), (1, 3, 0, 2)])
def test_parent_groups_and_a_column_of_dates(geo, order, on_error):
    """A row before the first date of the list gives None, wherever it stands."""
    rows = [
        ("France", "2010-01-01", "FRA"),
        ("France", "1950-01-01", None),
        ("Italy", "1950-01-01", None),
        ("United Kingdom", "2010-01-01", "GBR"),
    ]
    values, days, expected = zip(*(rows[place] for place in order), strict=True)
    context = {"parent_ids": ["EuropeanUnion"], "as_of": pd.Series(days)}
    with pytest.warns(UserWarning) as caught:
        found = geo.bulk(
            values=list(values),
            to="iso3",
            on_error=on_error,
            context=context,
        )
    assert found == list(expected)
    [warning] = caught
    assert warning.filename == __file__
    assert "2 rows" in str(warning.message)
    assert "1958-01-01" in str(warning.message)

    # Each row can still be explained, those before the first date too.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        batch = geo.bulk(values=list(values), on_error=on_error, context=context)
    explained = [(card.status, card.entity_id) for card in batch.explain()]
    assert explained == [(row.status, row.entity_id) for row in batch.source]
    for card, code in zip(batch.explain(), expected, strict=True):
        assert ("1958-01-01" in card.as_text()) is (code is None)
    with pytest.raises(ResolutionError, match="1958-01-01"):
        geo.bulk(values=list(values), on_no_match="raise", context=context)

    # One date for the call is an error of the call, whatever the rows hold.
    for context in (
        rk.ResolutionContext(parent_ids=["EuropeanUnion"], as_of="1950-01-01"),
        {"parent_ids": pd.Series([["EuropeanUnion"]] * 4), "as_of": "1950-01-01"},
    ):
        with pytest.raises(GroupCoverageError):
            geo.bulk(values=list(values), context=context, on_error=on_error)
