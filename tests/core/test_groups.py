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
    GroupDefinition,
    GroupIndex,
    PublishedList,
    Publisher,
    members_on,
    publisher_labels,
    shipped_groups,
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
        ("EMDEs", None, "groups/IMF.Classification.EMDE"),
        ("Sub-Saharan Africa", "IMF", "groups/IMF.Region.SSA"),
        ("AES", None, "groups/AES"),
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


def test_labels_are_the_publishers_own_names():
    oecd = publisher_labels("OECD")
    assert oecd["congo"] == "country/COG"
    assert oecd["africa unspecified"] == "geo.region/oecd:298"
    assert oecd["indus basin"] == "INDUS"
    assert publisher_labels("UN")["congo"] == "country/COG"
    assert "congo" not in publisher_labels("World Bank")
