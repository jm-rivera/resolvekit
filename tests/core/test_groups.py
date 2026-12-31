"""The group catalogue reader, on the shipped file."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date

import pytest

from resolvekit import Resolver
from resolvekit._core.errors import (
    AmbiguousGroupError,
    AmbiguousResolutionError,
    GroupCoverageError,
    GroupNotFoundError,
    UnknownGroupSourceError,
)
from resolvekit._core.groups import (
    GroupDefinition,
    GroupIndex,
    PublishedList,
    Publisher,
    members_on,
    publisher_labels,
    shipped_groups,
)

DAC_AFRICA = "groups/OECD.DAC.Region.Africa"


# Module scope opens a resolver before ``empty_manifest`` hides the bundled modules.
@pytest.fixture(scope="module")
def geo() -> Iterator[Resolver]:
    modules = ["geo.countries", "geo.regions", "geo.continental_unions"]
    with Resolver.from_modules(module_ids=modules, warm=False) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def without_countries() -> Iterator[Resolver]:
    modules = ["geo.continental_unions"]
    with Resolver.from_modules(module_ids=modules, warm=False) as resolver:
        yield resolver


def _keys(group, as_of=None):
    return {member.key for member in members_on(group, as_of)}


@pytest.mark.parametrize(
    ("name", "source", "group_id"),
    [
        ("Africa", None, "groups/UN.M49.Africa"),
        ("  AFRICA ", "un", "groups/UN.M49.Africa"),
        ("Africa", "OECD", DAC_AFRICA),
        ("Africa", "DAC regions", DAC_AFRICA),
        ("Africa", "oecd dac regions", DAC_AFRICA),
        ("Africa", "OECD.DAC.Region", DAC_AFRICA),
        (DAC_AFRICA, None, DAC_AFRICA),
        ("Africa (DAC)", None, DAC_AFRICA),
        ("High income", "World Bank income groups", "groups/WB.IncomeGroup.High"),
        ("HIC", None, "groups/WB.IncomeGroup.High"),
        ("EU", None, "EuropeanUnion"),
        ("EuropeanUnion", None, "EuropeanUnion"),
        ("Total DAC", None, "groups/OECD.DAC"),
        ("EMDEs", None, "groups/IMF.Classification.EMDE"),
        ("Sub-Saharan Africa", "IMF", "groups/IMF.Region.SSA"),
        ("AES", None, "groups/AES"),
        ("South Asia", "UN", "groups/UN.M49.SouthernAsia"),
        ("South Asia", "World Bank", "groups/WB.Region.SAS"),
        ("Latin America", "UN", "groups/UN.M49.LatinAmericaAndCaribbean"),
        ("Latin America", "World Bank", "groups/WB.Region.LCN"),
        # Other names of the default list, which other lists have too.
        ("CIS", None, "groups/CIS"),
        ("East Asia", None, "groups/UN.M49.EasternAsia"),
        ("Southeast Asia", None, "groups/UN.M49.SouthEasternAsia"),
        # The ID of a region that several groups define.
        ("wikidataId/Q15", None, "groups/UN.M49.Africa"),
        ("wikidataId/Q15", "OECD", DAC_AFRICA),
        # Short names.
        ("Commonwealth", None, "groups/Commonwealth"),
        ("CoE", None, "groups/CoE"),
        ("LAS", None, "groups/ArabLeague"),
        ("SSA", None, "groups/UN.M49.SubSaharanAfrica"),
        ("SSA", "World Bank", "groups/WB.Region.SSF"),
        ("LMIC", "World Bank income groups", "groups/WB.IncomeGroup.LowerMiddle"),
        ("LMICs", "WB aggregates", "groups/WB.Aggregate.LMY"),
        ("OECD members", None, "groups/OECD"),
        ("WHO African Region", None, "groups/WHO.Region.AFR"),
        ("AFRO", None, "groups/WHO.Region.AFR"),
        ("EA19", None, "groups/EU.EuroArea.EA19"),
        ("Euro area (19)", None, "groups/EU.EuroArea.EA19"),
        # A super-region that no region divides is also a region.
        ("South Asia", "IHME GBD regions", "groups/IHME.Region.SAS"),
    ],
)
def test_group_by_name_and_source(name, source, group_id):
    assert shipped_groups().get(name, source=source).id == group_id


def test_unknown_names_and_sources_say_what_exists():
    with pytest.raises(GroupNotFoundError) as caught:
        shipped_groups().get("Westen Africa", source="OECD")
    assert caught.value.suggestions[0] == "Western Africa"
    assert caught.value.sources == ()

    with pytest.raises(GroupNotFoundError) as caught:
        shipped_groups().get("Africa", source="World Bank")
    assert {"OECD", "UN"} <= set(caught.value.sources)

    with pytest.raises(UnknownGroupSourceError) as caught:
        shipped_groups().get("Africa", source="Nobody")
    assert {"OECD", "UN"} <= set(caught.value.available)
    with pytest.raises(UnknownGroupSourceError):
        shipped_groups().find(member="country/FRA", source="Nobody")


def test_several_groups_without_a_default_are_ambiguous():
    def club(publisher, **options):
        published = PublishedList(
            id=publisher, publisher=publisher, name="Members", names=(), **options
        )
        return GroupDefinition(
            f"groups/{publisher}", published, None, "Club", (), None, (), ()
        )

    def index(*groups):
        return GroupIndex(groups, [Publisher(one, ()) for one in ("A", "B", "C")])

    plain = index(club("A"), club("B"))
    with pytest.raises(AmbiguousGroupError) as caught:
        plain.get("Club")
    assert [choice[0] for choice in caught.value.choices] == ["groups/A", "groups/B"]
    assert caught.value.calls == (
        'group("Club", source="A")',
        'group("Club", source="B")',
    )
    assert plain.get("Club", source="B members").id == "groups/B"

    default = index(club("A"), club("B", default=True))
    assert default.get("Club").id == "groups/B"
    assert default.call(default.get("Club")) == 'group("Club")'
    # A default never decides over a list in the user's own data.
    with pytest.raises(AmbiguousGroupError):
        index(club("B", default=True), club("C", shipped=False)).get("Club")


@pytest.mark.parametrize(
    ("name", "publishers"),
    [
        ("South Asia", {"UN", "World Bank", "UNICEF", "UNDP", "IHME"}),
        # A region and a super-region, in two lists of one publisher.
        ("North Africa and Middle East", {"IHME"}),
        (
            "Latin America",
            {"UN", "World Bank", "World Inequality Database", "Maddison Project"},
        ),
        (
            "MENA",
            {
                "World Bank",
                "UNICEF",
                "World Inequality Database",
                "Maddison Project",
                "Pew Research Center",
            },
        ),
        # M.49 has two groups that define this region.
        ("wikidataId/Q49", {"UN", "World Bank", "UNICEF", "OECD"}),
    ],
)
def test_a_name_with_several_meanings_lists_a_call_for_each(geo, name, publishers):
    with pytest.raises(AmbiguousGroupError) as caught:
        geo.group(name)
    error = caught.value
    assert {publisher for _, publisher, _ in error.choices} == publishers
    opened = [eval(call, {"group": geo.group}).id for call in error.calls]
    assert opened == [group_id for group_id, _, _ in error.choices]
    if not name.startswith("wikidataId/"):
        # Each call says whose definition it opens.
        assert all("source=" in call and name in call for call in error.calls)


@pytest.mark.parametrize(
    ("name", "source", "others"),
    [
        ("South Asia", "UN", {"World Bank", "UNICEF", "UNDP", "IHME"}),
        ("Southern Asia", None, {"FAO", "ILO"}),
        # Only the OECD has the first name, and the ID is no name of another group.
        ("Africa (DAC)", None, {"UN", "FAO"}),
        ("wikidataId/Q15", None, {"OECD", "FAO"}),
    ],
)
def test_the_printed_hint_leads_to_the_other_definitions(geo, name, source, others):
    group = geo.group(name, source=source)
    printed = re.search(r"(\d+) other definitions, see (groups\(.+\))>", repr(group))
    assert printed is not None
    found = eval(printed[2], {"groups": geo.groups})
    assert group in found
    assert len(found) == int(printed[1]) + 1
    assert others <= {one.publisher for one in found}


def test_a_source_or_a_name_lists_its_groups():
    income = shipped_groups().find(source="World Bank income groups")
    assert [group.code for group in income] == ["HIC", "UMC", "LMC", "LIC"]
    found = [group.list.publisher for group in shipped_groups().find("Africa")]
    # The default list comes first.
    assert found[0] == "UN"
    assert "OECD" in found


def test_members_follow_half_open_dates():
    europe = shipped_groups().get("EU")
    assert "country/GBR" in _keys(europe, date(2020, 1, 31))
    assert "country/GBR" not in _keys(europe, date(2020, 2, 1))
    assert len(_keys(europe)) == 27
    with pytest.raises(GroupCoverageError) as caught:
        members_on(europe, date(1957, 12, 31))
    assert caught.value.history_from == date(1958, 1, 1)
    # A fixed group has no dates.
    assert len(_keys(shipped_groups().get("EU28"), date(1900, 1, 1))) == 28


def test_a_date_before_the_only_edition_of_a_list_is_explained(geo):
    with pytest.raises(GroupCoverageError) as caught:
        geo.group("Africa", as_of="2015-01-01")
    # The first date is only the day on which the list was read.
    assert "current edition" in str(caught.value)
    assert "leave out as_of" in (caught.value.hint or "")
    with pytest.raises(GroupCoverageError) as caught:
        geo.group("EU", as_of="1950-01-01")
    assert "current edition" not in str(caught.value)
    assert 'as_of="1958-01-01"' in (caught.value.hint or "")


def test_dac_africa_holds_its_regional_lines():
    lines = {
        key
        for key in _keys(shipped_groups().get("Africa", source="OECD"))
        if "country/" not in key
    }
    codes = (298, 189, 289, 1027, 1028, 1029, 1030)
    assert lines == {
        "EastAfricanCommunity",
        *(f"geo.region/oecd:{code}" for code in codes),
    }
    # The Indus Basin has no record in the packs.
    assert "INDUS" in _keys(shipped_groups().get("Asia", source="OECD"))


def test_m49_leaves_out_what_the_un_does_not_list():
    world = _keys(shipped_groups().get("World"))
    assert len(world) == 248
    assert world.isdisjoint({"country/XKS", "country/TWN"})
    assert len(_keys(shipped_groups().get("Africa"))) == 60


def test_entity_stands_for_a_group_only_when_it_is_the_same_thing():
    (ldc,) = shipped_groups().for_entity("undata-geo/G00404000")
    assert ldc.id == "groups/UN.LDC"
    # Africa is a region that several groups define.
    assert shipped_groups().for_entity("wikidataId/Q15") == ()
    assert shipped_groups().get("Africa").defines == "wikidataId/Q15"


def test_find_by_member_ignores_the_date():
    ids = {group.id for group in shipped_groups().find(member="country/GBR")}
    assert {"EuropeanUnion", "groups/EU28", "groups/NATO"} <= ids
    assert "groups/AU" not in ids


@pytest.mark.parametrize(
    ("member", "group_id"),
    [
        # resolve() corrects this code to Indonesia.
        ("INDUS", "groups/OECD.DAC.Region.SouthAndCentralAsia"),
        ("Indus Basin", "groups/OECD.DAC.Region.SouthAndCentralAsia"),
        ("MKNG", "groups/OECD.DAC.Region.FarEastAsia"),
        ("W_O", "groups/OECD.NonDAC"),
        ("Channel Islands", "groups/WB.IncomeGroup.High"),
        ("Africa unspecified", DAC_AFRICA),
    ],
)
def test_groups_of_a_publishers_own_line(geo, member, group_id):
    found = geo.groups(member=member)
    assert group_id in {group.id for group in found}
    assert all(group.contains(member) for group in found)


def test_a_line_code_that_is_also_a_country_code_is_ambiguous(geo):
    assert any(group.publisher == "World Bank" for group in geo.groups(member="CHI"))
    rows = [{"iso3": "CHL", "alias": "CHI"}]
    with (
        geo.augment(rows, link_on=["iso3"], add_aliases="alias") as own,
        pytest.raises(AmbiguousResolutionError) as caught,
    ):
        own.groups(member="CHI")
    assert [one.entity_id for one in caught.value.candidates] == ["country/CHL", "CHI"]
    assert "'Channel Islands'" in (caught.value.hint or "")


def test_groups_of_a_country_that_no_loaded_pack_has(without_countries):
    found = {group.id for group in without_countries.groups(member="country/FRA")}
    assert "EuropeanUnion" in found


def test_labels_are_the_publishers_own_names():
    oecd = publisher_labels("OECD")
    assert oecd["congo"] == "country/COG"
    assert oecd["africa unspecified"] == "geo.region/oecd:298"
    assert oecd["indus basin"] == "INDUS"
    assert publisher_labels("UN")["congo"] == "country/COG"
    assert "congo" not in publisher_labels("World Bank")
