"""The group catalogue reader, on the shipped file."""

from __future__ import annotations

from datetime import date

import pytest

from resolvekit.core.errors import (
    AmbiguousGroupError,
    GroupCoverageError,
    GroupNotFoundError,
    UnknownGroupSourceError,
)
from resolvekit.core.groups import (
    find_groups,
    get_group,
    group_for_entity,
    groups_of,
    lookup,
    members_on,
    publisher_labels,
)

DAC_AFRICA = "groups/OECD.DAC.Region.Africa"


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
    ],
)
def test_group_by_name_and_source(name, source, group_id):
    assert get_group(name, source=source).id == group_id


def test_unknown_names_and_sources_say_what_exists():
    with pytest.raises(GroupNotFoundError) as caught:
        get_group("Westen Africa", source="OECD")
    assert caught.value.suggestions[0] == "Western Africa"
    assert caught.value.sources == ()

    with pytest.raises(GroupNotFoundError) as caught:
        get_group("Africa", source="World Bank")
    assert caught.value.sources == ("OECD", "UN")

    with pytest.raises(UnknownGroupSourceError) as caught:
        get_group("Africa", source="Nobody")
    assert caught.value.available == ("OECD", "UN")
    with pytest.raises(UnknownGroupSourceError):
        groups_of("country/FRA", source="Nobody")


def test_several_groups_without_a_default_are_ambiguous(monkeypatch):
    found = (get_group("NATO"), get_group("G7"))
    monkeypatch.setattr(lookup, "_named", lambda name: found)
    with pytest.raises(AmbiguousGroupError) as caught:
        get_group("Club")
    assert [choice[0] for choice in caught.value.choices] == [
        "groups/NATO",
        "groups/G7",
    ]


def test_a_source_or_a_name_lists_its_groups():
    income = find_groups(source="World Bank")
    assert [group.code for group in income] == ["HIC", "UMC", "LMC", "LIC"]
    assert [group.list.publisher for group in find_groups("Africa")] == ["OECD", "UN"]


def test_members_follow_half_open_dates():
    europe = get_group("EU")
    assert "country/GBR" in _keys(europe, date(2020, 1, 31))
    assert "country/GBR" not in _keys(europe, date(2020, 2, 1))
    assert len(_keys(europe)) == 27
    with pytest.raises(GroupCoverageError) as caught:
        members_on(europe, date(1957, 12, 31))
    assert caught.value.history_from == date(1958, 1, 1)
    # A fixed group has no dates.
    assert len(_keys(get_group("EU28"), date(1900, 1, 1))) == 28


def test_dac_africa_holds_its_regional_lines():
    lines = {
        key
        for key in _keys(get_group("Africa", source="OECD"))
        if "country/" not in key
    }
    codes = (298, 189, 289, 1027, 1028, 1029, 1030)
    assert lines == {
        "EastAfricanCommunity",
        *(f"geo.region/oecd:{code}" for code in codes),
    }
    # The Indus Basin has no record in the packs.
    assert "INDUS" in _keys(get_group("Asia", source="OECD"))


def test_m49_leaves_out_what_the_un_does_not_list():
    world = _keys(get_group("World"))
    assert len(world) == 248
    assert world.isdisjoint({"country/XKS", "country/TWN"})
    assert len(_keys(get_group("Africa"))) == 60


def test_entity_stands_for_a_group_only_when_it_is_the_same_thing():
    ldc = group_for_entity("undata-geo/G00404000")
    assert ldc is not None
    assert ldc.id == "groups/UN.LDC"
    # Africa is a region that several groups define.
    assert group_for_entity("wikidataId/Q15") is None
    assert get_group("Africa").defines == "wikidataId/Q15"


def test_groups_of_a_member_depend_on_the_date():
    def ids(as_of=None):
        return {group.id for group in groups_of("country/GBR", as_of=as_of)}

    assert "EuropeanUnion" in ids(date(2019, 1, 1))
    assert "EuropeanUnion" not in ids()
    # The income groups do not go back to 2019, and a fixed group has no dates.
    assert "groups/WB.IncomeGroup.High" in ids() - ids(date(2019, 1, 1))
    assert "groups/EU28" in ids() & ids(date(1900, 1, 1))
    assert [group.code for group in groups_of("country/GBR", source="World Bank")] == [
        "HIC"
    ]


def test_labels_are_the_publishers_own_names():
    oecd = publisher_labels("OECD")
    assert oecd["congo"] == "country/COG"
    assert oecd["africa unspecified"] == "geo.region/oecd:298"
    assert oecd["indus basin"] == "INDUS"
    assert publisher_labels("UN")["congo"] == "country/COG"
    assert "congo" not in publisher_labels("World Bank")
