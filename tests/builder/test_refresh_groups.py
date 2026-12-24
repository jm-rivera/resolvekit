"""The refresh of the group lists: parsers, update rules, and the command."""

from __future__ import annotations

import io
import json
from datetime import date, timedelta
from email.message import Message
from urllib.error import HTTPError

import openpyxl
import pytest
import yaml

from resolvekit.builder.group_snapshots import (
    PUBLISHERS_FILE,
    SNAPSHOTS_DIR,
    GroupSnapshot,
    ListSnapshot,
    MemberSnapshot,
    dump_list,
    load_list,
    load_lists,
    overdue_lists,
    write_list,
)
from scripts.data_maintenance.refresh_groups import (
    __main__ as command,
)
from scripts.data_maintenance.refresh_groups import (
    oecd,
    our_world_in_data,
    population_prospects,
    unctad,
    undp,
    united_nations,
    world_bank,
)
from scripts.data_maintenance.refresh_groups import (
    source as source_module,
)
from scripts.data_maintenance.refresh_groups.hand_kept import Comparison, Difference
from scripts.data_maintenance.refresh_groups.packs import read_packs
from scripts.data_maintenance.refresh_groups.report import Outcome, summarize
from scripts.data_maintenance.refresh_groups.source import (
    Download,
    Source,
    SourceError,
)
from scripts.data_maintenance.refresh_groups.update import (
    held_on,
    losses,
    next_snapshot,
)

TODAY = date(2026, 12, 24)
URL = "https://example.org/file"


@pytest.fixture(scope="module")
def packs():
    return read_packs()


# Parsers


def _workbook(sheets):
    workbook = openpyxl.Workbook()
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    content = io.BytesIO()
    workbook.save(content)
    return Download(URL, content.getvalue())


def _lines(snapshot, suffix):
    group = next(g for g in snapshot.groups if g.id.endswith(suffix))
    return [(m.key, m.valid_from, m.valid_until) for m in group.members]


def _keys(group):
    return [m.key for m in group.members]


def test_income_of_a_fiscal_year_counts_from_july_of_the_year_before(packs):
    file = _workbook(
        {
            "Country Analytical History": [
                [None, "Bank's fiscal year:", "FY99", "FY00", "FY26", "FY27"],
                [None, "Data for calendar year :", 1997, 1998, 2024, 2025],
                ["FRA", "France", "H", "H", "H", "H"],
                ["ZMB", "Zambia", "L", "LM", "LM*", "L"],
                ["CHI", "Channel Islands", "..", "..", "..", "H"],
            ]
        }
    )
    (income,) = world_bank.parse_income([file], packs, TODAY)
    assert (income.edition, income.published) == ("FY27", date(2026, 7, 1))
    assert (income.history_from, income.check_after) == (
        date(1998, 7, 1),
        date(2027, 7, 1),
    )
    assert _lines(income, "HIC") == [
        ("FRA", None, None),
        ("code CHI", date(2026, 7, 1), None),
    ]
    assert _lines(income, "LMC") == [("ZMB", date(1999, 7, 1), date(2026, 7, 1))]
    assert _lines(income, "LIC") == [
        ("ZMB", None, date(1999, 7, 1)),
        ("ZMB", date(2026, 7, 1), None),
    ]


def _income_workbook(*labels, france, zambia):
    return _workbook(
        {
            "Country Analytical History": [
                [None, "Bank's fiscal year:", *labels],
                ["FRA", "France", *france],
                ["ZMB", "Zambia", *zambia],
            ]
        }
    )


def test_a_year_without_values_is_no_edition(packs):
    def parse(**values):
        file = _income_workbook("FY26", "FY27", "FY28", **values)
        return world_bank.parse_income([file], packs, TODAY)[0]

    income = parse(france=["H", "H", None], zambia=["L", "LM", ".."])
    assert (income.edition, income.check_after) == ("FY27", date(2027, 7, 1))
    assert _lines(income, "HIC") == [("FRA", None, None)]
    assert _lines(income, "LMC") == [("ZMB", date(2026, 7, 1), None)]
    # An empty year before the newest is a fault in the file.
    with pytest.raises(SourceError):
        parse(france=["H", None, "H"], zambia=["L", None, "L"])


def test_year_of_the_class_history_is_the_one_in_which_the_fiscal_year_starts(packs):
    rows = [["country", "country_name", "year", "fcv", "income", "lending", "Notes"]]
    for year, fcv, lending in (
        (1999, "", "IBRD"),
        (2025, "", "IBRD"),
        (2026, "Yes", "IDA"),
    ):
        rows.append(["LBN", "Lebanon", year, fcv, "", lending, ""])
        rows.append(["HTI", "Haiti", year, "Yes", "", "Blend", ""])
    lending, fragile = world_bank.parse_lending_and_fragility(
        [_workbook({"list": rows})], packs, TODAY
    )
    changed = date(2026, 7, 1)
    assert lending.history_from == fragile.history_from == date(2025, 7, 1)
    assert _lines(lending, "IBD") == [("LBN", None, changed)]
    assert _lines(lending, "IDX") == [("LBN", changed, None)]
    assert _lines(fragile, "WB.FCV") == [("LBN", changed, None), ("HTI", None, None)]


def test_regions_are_split_from_aggregates_and_copies(packs):
    france = ("FRA", "France")
    file = _workbook(
        {
            "List of economies": [
                ["Economy", "Code", "Region"],
                ["France", "FRA", "Europe & Central Asia"],
            ],
            "composition": [
                [
                    "WB_Group_Code",
                    "WB_Group_Name",
                    "WB_Country_Code",
                    "WB_Country_Name",
                ],
                ["ECS", "Europe & Central Asia", *france],
                ["WLD", "World", *france],
                ["HIC", "High income", *france],
                ["EUU", "European Union", *france],
            ],
            "notes": [["For FY27 (July 1, 2026 to June 30, 2027), the groups are"]],
        }
    )
    regions, aggregates = world_bank.parse_regions_and_aggregates([file], packs, TODAY)
    assert [group.code for group in regions.groups] == ["ECS"]
    assert [group.code for group in aggregates.groups] == ["WLD"]
    assert regions.published == date(2026, 7, 1)


def _node(code, name, *children):
    return {"geoAreaCode": code, "geoAreaName": name, "children": list(children)}


def _tree():
    kenya, haiti = _node(404, "Kenya"), _node(332, "Haiti")
    canada, kosovo = _node(124, "Canada"), _node(412, "Kosovo")
    africa = _node(2, "Africa", kenya)
    caribbean = _node(29, "Caribbean", haiti)
    northern = _node(21, "Northern America", canada)
    central = _node(13, "Central America", _node(320, "Guatemala"))
    americas = _node(19, "Americas", caribbean, northern, central)
    europe = _node(150, "Europe", kosovo, _node(250, "France"))
    trees = [
        _node(1, united_nations._CONTINENTS, africa, americas, europe),
        _node(1, united_nations._SDG_REGIONS, _node(202, "Sub-Saharan Africa", kenya)),
        _node(432, united_nations._LLDC, _node(1, "LLDC Africa", kenya)),
        _node(722, united_nations._SIDS, _node(2, "SIDS Americas", haiti)),
    ]
    return Download(URL, json.dumps(trees).encode())


def test_area_tree_gives_m49_and_its_groups(packs):
    m49, sdg, lldc, sids = united_nations.parse_regions([_tree()], packs, TODAY)
    by_code = {group.code: set(_keys(group)) for group in m49.groups}
    assert by_code["001"] == {"KEN", "HTI", "CAN", "GTM", "FRA"}
    assert by_code["003"] == {"HTI", "CAN", "GTM"}
    assert by_code["150"] == {"FRA"}, "Kosovo is not in M.49"
    assert [group.code for group in sdg.groups] == ["202"]
    assert [group.id for group in lldc.groups] == [
        "groups/UN.LLDC",
        "groups/UN.LLDC.Africa",
    ]
    assert _keys(sids.groups[0]) == ["HTI"]


def _least_developed_tree(packs, current):
    """A tree with every country that was ever on the list, and those on it now."""
    numeric = {
        packs.iso3.get(entity_id): code
        for code, entity_id in packs.codes["iso_numeric"].items()
    }
    ever = [_node(int(numeric[i]), i) for i in united_nations._LDC_INCLUDED]
    now = [_node(int(numeric[i]), i) for i in sorted(current)]
    trees = [
        _node(1, united_nations._CONTINENTS, _node(2, "Africa", *ever)),
        _node(199, united_nations._LDC, _node(927, "LDC Africa", *now)),
    ]
    return Download(URL, json.dumps(trees).encode())


def test_least_developed_countries_must_match_the_area_tree(packs):
    current = united_nations._LDC_INCLUDED.keys() - united_nations._LDC_GRADUATED.keys()
    file = _least_developed_tree(packs, current)
    (snapshot,) = united_nations.parse_least_developed([file], packs, TODAY)
    lines = set(_lines(snapshot, "UN.LDC"))
    assert ("LAO", date(1971, 11, 18), date(2026, 11, 24)) in lines
    assert ("SEN", date(2000, 1, 1), None) in lines
    assert held_on(snapshot.groups[0], TODAY).keys() == current
    assert snapshot.check_after == TODAY.replace(year=2027, month=12, day=13)

    for wrong in (current - {"SEN"}, current | {"LAO"}):
        with pytest.raises(SourceError):
            united_nations.parse_least_developed(
                [_least_developed_tree(packs, wrong)], packs, TODAY
            )
    # A country that should have graduated by now is a reason to look.
    with pytest.raises(SourceError):
        united_nations.parse_least_developed([file], packs, date(2027, 12, 13))


def _regional_groups_page(*states):
    cells = "".join(f"<td>{state}</td>" for state in states)
    return Download(
        URL, f"<table><h2>African States</h2><tr>{cells}</tr></table>".encode()
    )


def test_regional_groups_are_matched_by_their_name_in_m49(packs):
    tree = _tree()
    page = _regional_groups_page("Kenya", "<b>Haiti</b>*", "")
    (groups,) = united_nations.parse_regional_groups([page, tree], packs, TODAY)
    assert [(g.name, _keys(g)) for g in groups.groups] == [
        ("African States", ["KEN", "HTI"])
    ]
    with pytest.raises(SourceError):
        united_nations.parse_regional_groups(
            [_regional_groups_page("Atlantis"), tree], packs, TODAY
        )


def test_locations_need_every_group_that_is_read(packs):
    header = ["ParentID", "ISO3Code", "LocPrintName"]
    tables = (
        population_prospects._DEVELOPMENT,
        population_prospects._COMMISSIONS,
        population_prospects._UNICEF_REGIONS,
    )
    rows = [
        [location, "FRA", "France"]
        for table in tables
        for location, _ in table.values()
    ]
    development, _, unicef = population_prospects.parse_locations(
        [_workbook({"Aggregation_Lists": [header, *rows]})], packs, TODAY
    )
    assert (development.publisher, unicef.publisher) == ("UN", "UNICEF")
    assert all(_keys(group) == ["FRA"] for group in unicef.groups)
    with pytest.raises(SourceError):
        population_prospects.parse_locations(
            [_workbook({"Aggregation_Lists": [header, *rows[1:]]})], packs, TODAY
        )


_SDMX = (
    'xmlns:s="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure" '
    'xmlns:c="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common"'
)


def _hierarchy(list_id, version, tree):
    def entry(code, below):
        children = "".join(entry(*item) for item in below.items())
        return (
            f'<s:HierarchicalCode><s:CodeID><Ref id="{code}"/></s:CodeID>'
            f"{children}</s:HierarchicalCode>"
        )

    entries = "".join(entry(*item) for item in tree.items())
    # The OECD repeats the hierarchy per language.
    hierarchy = f"<s:Hierarchy>{entries}</s:Hierarchy>" * 2
    return Download(
        URL,
        f'<m {_SDMX}><s:HierarchicalCodelist id="{list_id}" version="{version}">'
        f"{hierarchy}</s:HierarchicalCodelist></m>".encode(),
    )


def _code_names(**names):
    codes = "".join(
        f'<s:Code id="{code}"><c:Name xml:lang="fr">?</c:Name>'
        f'<c:Name xml:lang="en">{name}</c:Name></s:Code>'
        for code, name in names.items()
    )
    return Download(URL, f"<m {_SDMX}>{codes}</m>".encode())


def test_recipient_hierarchy_gives_regions_income_groups_and_recipients(packs):
    tree = _hierarchy(
        "HCL_DACRECIPIENTS",
        "1.7",
        {
            "DPGC": {"A": {"A2": {"BMU": {}}, "A5": {"HTI": {}, "A5_X": {}}}},
            "LDC": {"HTI": {}},
            "OLIC": {"SYR": {}},
            "LMIC": {"KEN": {}},
            "UMIC": {"BRA": {}},
            "FSCAC": {"HTI": {}},
        },
    )
    names = _code_names(
        A="America",
        A2="Northern America",
        A5="Caribbean",
        INDUS="Indus Basin",
        BMU="Bermuda",
        HTI="Haiti",
        SYR="Syrian Arab Republic",
        KEN="Kenya",
        BRA="Brazil",
        LDC="LDCs",
        OLIC="Other low",
        LMIC="Lower",
        UMIC="Upper",
        FSCAC="Fragile",
    )
    tree = Download(tree.url, tree.content.replace(b'"A5_X"', b'"INDUS"'))
    regions, income, recipients, fragile = oecd.parse_recipients(
        [tree, names], packs, TODAY
    )
    assert regions.edition == "Code list version 1.7"
    assert {group.code: _keys(group) for group in regions.groups} == {
        "A": ["BMU", "HTI", "code INDUS"],
        "A2": ["BMU"],
        "A5": ["BMU", "HTI", "code INDUS"],
    }
    assert [_keys(group) for group in income.groups] == [
        ["HTI"],
        ["SYR"],
        ["KEN"],
        ["BRA"],
    ]
    assert _keys(recipients.groups[0]) == ["BRA", "HTI", "KEN", "SYR"]
    assert _keys(fragile.groups[0]) == ["HTI"]


def test_dac_has_the_european_union_and_a_group_without_it(packs):
    tree = _hierarchy(
        "HCL_DACDONORS",
        "1.6",
        {"DAC_EC": {"DAC": {"FRA": {}}, "4EU001": {}}, "WXDAC": {"W_O": {}}},
    )
    names = _code_names(
        **{"DAC_EC": "All", "DAC": "Countries", "4EU001": "EU Institutions"},
        FRA="France",
        WXDAC="Non-DAC",
        W_O="Other countries",
    )
    dac, others = oecd.parse_donors([tree, names], packs, TODAY)
    assert [_keys(group) for group in dac.groups] == [
        ["DAC/EUInstitutions", "FRA"],
        ["FRA"],
    ]
    assert _keys(others.groups[0]) == ["code W_O"]
    # The packs hold the EU institutions without this code, so the line keeps it.
    union = next(m for m in dac.groups[0].members if m.entity)
    assert (union.code, dac.code_system) == ("4EU001", "oecd:dotstat")


def _owid_regions(**members):
    """The file with one country in each region that is read, unless given."""
    codes = {
        **dict.fromkeys(our_world_in_data._CONTINENTS, "owid"),
        **{f"X_{one.defined_by}": one.defined_by for one in our_world_in_data._LISTS},
        "WHO_AMR": "who",
    }
    countries = {"FRA", "VCT", "OWID_KOS", "OWID_CZS", "OWID_USS", "NEW"}
    entries = [{"code": code, "name": code} for code in countries]
    entries += [
        {
            "code": code,
            "name": f"Region (X) ({defined_by})",
            "defined_by": defined_by,
            "members": members.get(code, ["FRA"]),
        }
        for code, defined_by in codes.items()
    ]
    comment = "# https://ghdx.healthdata.org/record/gbd-2023-hierarchies\n"
    return Download(URL, (comment + yaml.safe_dump(entries)).encode())


def test_regions_of_our_world_in_data_belong_to_who_defines_them(packs):
    file = _owid_regions(
        OWID_EUR=["FRA", "OWID_KOS", "OWID_CZS", "OWID_USS"], X_ilo_1=["X_ilo_2"]
    )
    lists = {
        one.id: one for one in our_world_in_data.parse_regions([file], packs, TODAY)
    }
    assert set(lists) == set(our_world_in_data.LISTS)
    # The USSR is in no pack.
    europe = next(g for g in lists["OWID.Continent"].groups if g.code == "OWID_EUR")
    assert _keys(europe) == ["FRA", "XKX", "CSK"]
    ilo = lists["ILO.Region"]
    assert (ilo.publisher, ilo.via, ilo.edition) == ("ILO", "Our World in Data", None)
    assert lists["OWID.Continent"].via is None
    assert lists["IHME.Region"].edition == "GBD 2023"
    assert [(g.name, _keys(g)) for g in ilo.groups] == [("Region (X)", ["FRA"])]
    with pytest.raises(SourceError):
        our_world_in_data.parse_regions([_owid_regions(X_pew=["NEW"])], packs, TODAY)


def test_correction_of_the_who_regions_fails_once_the_file_has_it(packs):
    """The parser adds a country that the file lacks, and only while it lacks it."""

    def americas(*members):
        file = _owid_regions(WHO_AMR=list(members))
        lists = our_world_in_data.parse_regions([file], packs, TODAY)
        (regions,) = (one for one in lists if one.id == "WHO.Region")
        return next(_keys(g) for g in regions.groups if g.id.endswith(".AMR"))

    assert americas("FRA") == ["FRA", "VCT"]
    with pytest.raises(SourceError):
        americas("FRA", "VCT")


def _composite_indices(*rows):
    text = "\n".join(("iso3,country,hdicode,region", *rows))
    return Download("https://example.org/HDR26_Composite.csv", text.encode("cp1252"))


def test_human_development_groups_leave_out_totals_and_empty_cells(packs):
    rows = [
        "FRA,France,Very High,",
        "CIV,Côte d'Ivoire,High,SSA",
        "HTI,Haiti,Medium,LAC",
        "AFG,Afghanistan,Low,SA",
        "PRK,North Korea,,EAP",
        "EGY,Egypt,High,AS",
        "ALB,Albania,Very High,ECA",
        "ZZE.AS,Arab States,,",
    ]
    tiers, regions = undp.parse_human_development(
        [_composite_indices(*rows)], packs, TODAY
    )
    assert tiers.edition == "Human Development Report 2026"
    assert [_keys(group) for group in tiers.groups] == [
        ["FRA", "ALB"],
        ["CIV", "EGY"],
        ["HTI"],
        ["AFG"],
    ]
    assert {key for group in regions.groups for key in _keys(group)} == {
        *("CIV", "HTI", "AFG", "PRK", "EGY", "ALB")
    }
    with pytest.raises(SourceError):
        undp.parse_human_development(
            [_composite_indices(*rows, "KEN,Kenya,Highest,SSA")], packs, TODAY
        )


def test_development_status_has_the_latest_edition_and_only_its_two_groups(packs):
    page = Download(
        URL, b"Classification update - May 2026 Classification update - June 2025"
    )
    table = Download(
        URL,
        "\ufeffParent_Code,Parent_Label,Child_Code,Child_Label\n"
        "0000,World,250,France\n"
        "1400,Developing economies,404,Kenya\n"
        "1400,Developing economies,736,Sudan (...2011)\n"
        "1500,Developed economies,250,France\n"
        "1500,Developed economies,412,Kosovo\n".encode(),
    )
    (status,) = unctad.parse_development_status([page, table], packs, TODAY)
    assert status.edition == "May 2026"
    assert {group.code: _keys(group) for group in status.groups} == {
        "1400": ["KEN"],
        "1500": ["FRA", "XKX"],
    }


@pytest.mark.parametrize(
    ("parse", "file", "missing"),
    [
        (
            world_bank.parse_income,
            _workbook({"Country Analytical History": [[None, "Fiscal year", "FY27"]]}),
            "Bank's fiscal year:",
        ),
        (
            world_bank.parse_lending_and_fragility,
            _workbook(
                {"list": [["country", "country_name", "year", "fcs", "lending"]]}
            ),
            "fcv",
        ),
        (
            world_bank.parse_regions_and_aggregates,
            _workbook({"List of economies": [["Economy", "Code", "Area"]]}),
            "Region",
        ),
        (
            population_prospects.parse_locations,
            _workbook({"Aggregation_Lists": [["ParentID", "ISO3", "LocPrintName"]]}),
            "ISO3Code",
        ),
        (undp.parse_human_development, _composite_indices(), None),
        (united_nations.parse_regions, Download(URL, b"[]"), united_nations._SIDS),
    ],
)
def test_changed_header_names_what_is_missing(packs, parse, file, missing):
    if missing is None:
        file = Download(file.url, file.content.replace(b"hdicode", b"tier"))
        missing = "hdicode"
    with pytest.raises(SourceError) as caught:
        parse([file], packs, TODAY)
    assert file.url in str(caught.value)
    assert missing in str(caught.value)


def test_failed_request_names_the_address(monkeypatch):
    def refuse(request, timeout):
        raise HTTPError(request.full_url, 404, "Not Found", Message(), None)

    monkeypatch.setattr(source_module, "urlopen", refuse)
    with pytest.raises(SourceError) as caught:
        source_module.fetch_url(f"{URL}?query=long")
    assert URL in str(caught.value)
    assert "404" in str(caught.value)
    assert "query" not in str(caught.value)


def test_link_must_be_the_only_one_on_its_page():
    parse = pytest.fail
    source = Source(("A",), (URL,), parse, link=r'"(\S+?_\d+\.xlsx)"')
    pages = {URL: b'"a_1.xlsx" "a.xlsx" "a_1.xlsx"', "a_1.xlsx": b"file"}
    assert source.read(pages.__getitem__) == (Download("a_1.xlsx", b"file"),)
    pages[URL] = b'"a_1.xlsx" "a_2.xlsx"'
    with pytest.raises(SourceError):
        source.read(pages.__getitem__)


# Shipped lists


@pytest.mark.parametrize(
    ("iso3", "before", "changed", "after"),
    [
        ("ZMB", "LMC", date(2022, 7, 1), "LIC"),
        ("ZMB", "LIC", date(2023, 7, 1), "LMC"),
        ("IDN", "LMC", date(2023, 7, 1), "UMC"),
        ("LBN", "UMC", date(2022, 7, 1), "LMC"),
        ("RUS", "UMC", date(2024, 7, 1), "HIC"),
        ("BGR", "UMC", date(2024, 7, 1), "HIC"),
    ],
)
def test_income_group_changed_on_the_day_the_bank_published_it(
    iso3, before, changed, after
):
    income = load_list(SNAPSHOTS_DIR / "WB.IncomeGroup.yaml")

    def code_on(day):
        return [group.code for group in income.groups if iso3 in held_on(group, day)]

    assert code_on(changed - timedelta(days=1)) == [before]
    assert code_on(changed) == [after]


# Update rules


def _snapshot(*groups, **fields):
    """A list read on 1 March 2025. Each group is its members, by letter and dates."""
    defaults = {
        "id": "UN.Test",
        "publisher": "UN",
        "name": "Test",
        "read": date(2025, 3, 1),
        "url": URL,
        "licence": "CC BY 4.0",
        "history_from": date(2025, 3, 1),
        "check_after": date(2026, 3, 1),
        "groups": tuple(
            GroupSnapshot(
                id=f"groups/UN.Test.{n}",
                code=str(n),
                name=f"Test group {n}",
                members=tuple(map(_line, members)),
            )
            for n, members in enumerate(groups or (["FRA"],))
        ),
    }
    return ListSnapshot(**{**defaults, **fields})


def _line(member):
    iso3, *period = (member,) if isinstance(member, str) else member
    return MemberSnapshot(
        iso3=iso3, **dict(zip(("valid_from", "valid_until"), period, strict=False))
    )


def _read_again(*groups, day=TODAY, **fields):
    dates = {
        "read": day,
        "history_from": day,
        "check_after": day.replace(year=day.year + 1),
    }
    return _snapshot(*groups, **{**dates, **fields})


def _sorted_lines(snapshot, n=0):
    return sorted(_lines(snapshot, f".{n}"), key=lambda line: (line[0], line[1:2]))


def test_change_is_dated_and_curated_fields_stay():
    old = _snapshot(["FRA", "DEU"], ["ITA"], default=True, names=("Tests",))
    curated = {"defines": "m49/001", "entities": ("node/x",), "names": ("First",)}
    first = old.groups[0].model_copy(update={**curated, "id": "groups/UN.Test.Own"})
    old = old.model_copy(update={"groups": (first, old.groups[1])})
    new = _read_again(["FRA", "ESP"], ["ITA"])
    renamed = new.groups[0].model_copy(update={"name": "Renamed"})
    new = new.model_copy(update={"groups": (renamed, new.groups[1])})

    merged = next_snapshot(old, new, today=TODAY)
    assert (merged.default, merged.names) == (True, ("Tests",))
    group = merged.groups[0]
    assert (group.id, group.defines, group.entities) == (
        "groups/UN.Test.Own",
        "m49/001",
        ("node/x",),
    )
    assert (group.name, group.names) == ("Renamed", ("First", "Test group 0"))
    assert _sorted_lines(merged.model_copy(update={"groups": (group,)}), "Own") == [
        ("DEU", None, TODAY),
        ("ESP", TODAY, None),
        ("FRA", None, None),
    ]
    assert merged.history_from == date(2025, 3, 1)
    assert (merged.edition, merged.read) == (None, TODAY)


def test_change_counts_from_the_date_of_the_edition():
    old = _snapshot(["FRA", "DEU"], published=date(2024, 7, 1), history_from=None)
    new = _read_again(["FRA"], published=date(2026, 7, 1), edition="2026")
    merged = next_snapshot(old, new, today=TODAY)
    assert _sorted_lines(merged) == [
        ("DEU", None, date(2026, 7, 1)),
        ("FRA", None, None),
    ]
    assert merged.history_from == date(2024, 7, 1)


def test_member_that_returns_gets_a_new_line_or_the_old_one_on_the_same_day():
    left = date(2025, 6, 1)
    old = _snapshot([("FRA", None, left), "DEU"])
    later = next_snapshot(old, _read_again(["FRA", "DEU"]), today=TODAY)
    assert set(_lines(later, ".0")) == {
        ("DEU", None, None),
        ("FRA", None, left),
        ("FRA", TODAY, None),
    }
    same_day = next_snapshot(old, _read_again(["FRA", "DEU"], day=left), today=left)
    assert _sorted_lines(same_day) == [("DEU", None, None), ("FRA", None, None)]


def test_correction_on_the_first_day_has_no_dates():
    first_day = date(2025, 3, 1)
    new = _read_again(["FRA", "ITA"], day=first_day)
    merged = next_snapshot(_snapshot(["FRA", "DEU"]), new, today=first_day)
    assert _sorted_lines(merged) == [("FRA", None, None), ("ITA", None, None)]


def test_published_history_replaces_every_line():
    old = _snapshot([("FRA", date(2025, 5, 1))], history_from=date(2025, 1, 1))
    joined = date(1970, 1, 1)
    new = _read_again([("FRA", joined)], history_from=date(1960, 1, 1))
    merged = next_snapshot(old, new, today=TODAY)
    assert _sorted_lines(merged) == [("FRA", joined, None)]
    assert merged.history_from == date(1960, 1, 1)


def test_unchanged_list_is_only_marked_as_read_when_a_check_was_due():
    old = _snapshot(["FRA"])
    before = date(2026, 2, 1)
    assert next_snapshot(old, _read_again(["FRA"], day=before), today=before) is old
    due = date(2026, 3, 1)
    checked = next_snapshot(old, _read_again(["FRA"], day=due), today=due)
    assert (checked.read, checked.check_after) == (due, date(2027, 3, 1))
    assert checked.groups == old.groups
    # A parser that knows the next edition keeps its date, and the list stays due.
    late = _read_again(["FRA"], day=due, check_after=old.check_after)
    assert next_snapshot(old, late, today=due) is old


def test_new_edition_without_changes_updates_its_label_and_dates():
    old = _snapshot(["FRA"], edition="LIST 1.6")
    new = _read_again(["FRA"], edition="LIST 1.7")
    merged = next_snapshot(old, new, today=TODAY)
    assert (merged.edition, merged.read) == ("LIST 1.7", TODAY)
    assert merged.check_after == new.check_after
    assert merged.groups == old.groups


_TEN = ["FRA", "DEU", "ITA", "ESP", "PRT", "GRC", "IRL", "NLD", "BEL", "LUX"]


@pytest.mark.parametrize(
    ("old", "new", "refused"),
    [
        pytest.param(_snapshot(_TEN), _read_again(_TEN[1:]), False, id="a-tenth"),
        pytest.param(_snapshot(_TEN), _read_again(_TEN[2:]), True, id="two-tenths"),
        pytest.param(
            _snapshot(["FRA"], ["DEU"]), _read_again(["FRA"]), True, id="group"
        ),
        pytest.param(
            _snapshot(edition="LIST 1.10"),
            _read_again(edition="LIST 1.9"),
            True,
            id="edition",
        ),
        pytest.param(
            _snapshot(published=date(2026, 7, 1)),
            _read_again(published=date(2025, 7, 1)),
            True,
            id="published",
        ),
        pytest.param(
            _snapshot([("FRA", date(2025, 4, 1))]),
            _read_again([("FRA", date(2025, 4, 1))], history_from=date(2025, 4, 1)),
            True,
            id="history",
        ),
        pytest.param(
            _snapshot(["FRA", ("DEU", None, date(2025, 4, 1))]),
            _read_again([("FRA", date(2025, 4, 1))], history_from=date(2025, 3, 1)),
            True,
            id="former-members",
        ),
        pytest.param(
            _snapshot([(one, date(2025, 4, 1)) for one in _TEN]),
            _read_again(
                [
                    *((one, date(2025, 4, 1), date(2027, 7, 1)) for one in _TEN[:2]),
                    *((one, date(2025, 4, 1)) for one in _TEN[2:]),
                ],
                history_from=date(2025, 3, 1),
            ),
            True,
            id="members-that-end-later",
        ),
        pytest.param(
            _snapshot([*_TEN, ("AUT", date(2027, 7, 1))]),
            _read_again(_TEN),
            False,
            id="a-tenth-later",
        ),
        pytest.param(
            _snapshot([(one, date(2025, 4, 1)) for one in _TEN]),
            _read_again(
                [
                    *((one, date(2025, 4, 1), date(2025, 5, 1)) for one in _TEN[:2]),
                    *((one, date(2025, 6, 1)) for one in _TEN[:2]),
                    *((one, date(2025, 4, 1)) for one in _TEN[2:]),
                ],
                history_from=date(2025, 3, 1),
            ),
            True,
            id="members-missing-for-a-month",
        ),
        pytest.param(
            _snapshot(_TEN, partition=True),
            _read_again(_TEN[1:], partition=True),
            True,
            id="in-no-group-any-more",
        ),
        pytest.param(
            _snapshot(_TEN, ["AUT"], partition=True),
            _read_again(_TEN[1:], ["AUT", _TEN[0]], partition=True),
            False,
            id="in-another-group",
        ),
    ],
)
def test_guard_refuses_lost_groups_members_history_and_older_editions(
    old, new, refused
):
    assert bool(losses(old, new, today=TODAY)) is refused


# The command


@pytest.fixture
def workspace(tmp_path):
    folder = tmp_path / "groups"
    folder.mkdir()
    (folder / PUBLISHERS_FILE).write_bytes(
        (SNAPSHOTS_DIR / PUBLISHERS_FILE).read_bytes()
    )
    return {
        "directory": folder,
        "catalogue": tmp_path / "groups.json",
        "page": tmp_path / "country-groups.md",
    }


def _source(*lists):
    return Source(
        tuple(snapshot.id for snapshot in lists), (URL,), lambda *_: list(lists)
    )


def _broken(*_):
    raise KeyError("sheet")


def test_a_failing_source_does_not_stop_the_others(workspace, packs):
    old = _snapshot(["FRA", "DEU"], ["ITA"], partition=True)
    write_list(old, workspace["directory"])
    sources = [
        Source(("UN.Broken",), (URL,), _broken),
        _source(_read_again(["FRA"], ["ITA", "DEU"], partition=True)),
        _source(_read_again(["ZZZ"], id="UN.Unknown", groups=_unknown_groups())),
    ]

    def run(**options):
        return command.refresh(
            sources, lambda _: b"", packs, today=TODAY, **workspace, **options
        )

    refused = run()
    assert set(refused.failures) == {"UN.Broken", "UN.Test", "UN.Unknown"}
    assert dump_list(load_list(workspace["directory"] / "UN.Test.yaml")) == dump_list(
        old
    )

    outcome = run(allow_losses=True)
    assert set(outcome.failures) == {"UN.Broken", "UN.Unknown"}
    files = {p: p.read_bytes() for p in workspace["directory"].iterdir()}
    files[workspace["catalogue"]] = workspace["catalogue"].read_bytes()
    assert len(json.loads(files[workspace["catalogue"]])["lists"]) == 1
    # The page is written with the catalogue, from the same lists.
    files[workspace["page"]] = workspace["page"].read_bytes()
    assert old.name in files[workspace["page"]].decode()

    summary = summarize(outcome, packs, today=TODAY)
    assert "UN.Broken" in summary
    assert f"Germany moved from Test group 0 to Test group 1, from {TODAY}" in summary
    assert "--list UN.Test --allow-losses" in refused.failures["UN.Test"]
    assert URL in refused.failures["UN.Broken"]

    # A second run finds nothing to write.
    assert run().changes == []
    assert all(path.read_bytes() == content for path, content in files.items())


def test_an_edition_that_is_not_in_force_is_refused(workspace, packs):
    tomorrow = TODAY + timedelta(days=1)
    source = _source(_snapshot(edition="2027", published=tomorrow))

    def run(today):
        return command.refresh(
            [source],
            lambda _: b"",
            packs,
            today=today,
            allow_losses=True,
            **workspace,
        )

    assert set(run(TODAY).failures) == {"UN.Test"}
    assert not (workspace["directory"] / "UN.Test.yaml").exists()
    assert not run(tomorrow).failures


def test_summary_gives_every_changed_period_with_its_dates(packs):
    joined, left, later = date(2001, 1, 1), date(2009, 7, 1), date(2027, 7, 1)
    old = _snapshot(
        [
            ("FRA", joined),
            ("DEU", joined),
            ("ITA", joined, left),
            ("ESP", joined),
            ("PRT", None, left),
        ]
    )
    new = _read_again(
        [
            ("FRA", joined, later),
            ("DEU", joined, left),
            ("ITA", joined, date(2010, 7, 1)),
            ("ESP", date(2002, 1, 1)),
            ("PRT", None, left),
            ("GRC", left),
            ("IRL", later),
        ]
    )
    summary = summarize(Outcome([(old, new)]), packs, today=TODAY).splitlines()
    assert [line for line in summary if "Test group 0" in line] == [
        "- Test group 0: added Greece, from 2009-07-01",
        "- Test group 0: to be added Ireland, from 2027-07-01",
        "- Test group 0: removed Germany, from 2009-07-01",
        "- Test group 0: to be removed France, from 2027-07-01",
        "- Test group 0: periods of Italy were 2001-01-01 to 2009-07-01, and are "
        "now 2001-01-01 to 2010-07-01",
        "- Test group 0: periods of Spain were 2001-01-01 to now, and are "
        "now 2002-01-01 to now",
    ]


def _unknown_groups():
    member = MemberSnapshot(iso3="ZZZ")
    return (GroupSnapshot(id="groups/UN.Unknown", name="Unknown", members=(member,)),)


def test_check_fails_when_a_list_is_due(monkeypatch, capsys):
    monkeypatch.setattr(command, "load_lists", lambda: (_snapshot(),))
    assert command.main(["--check"]) == 1
    assert "UN.Test" in capsys.readouterr().out
    current = _snapshot(check_after=date(9999, 1, 1))
    monkeypatch.setattr(command, "load_lists", lambda: (current,))
    assert command.main(["--check"]) == 0
    assert "9999-01-01, UN.Test" in capsys.readouterr().out


def test_a_check_by_a_person_moves_the_next_one(workspace, capsys):
    folder = workspace["directory"]
    write_list(_snapshot(), folder)
    other = GroupSnapshot(id="groups/UN.Other", name="Other", members=(_line("FRA"),))
    write_list(_snapshot(id="UN.Other", name="Other", groups=(other,)), folder)
    assert command.mark_checked(["UN.Test"], today=TODAY, **workspace) == 0
    lists = {snapshot.id: snapshot for snapshot in load_lists(folder)}
    assert lists["UN.Test"].read == TODAY
    assert not overdue_lists([lists["UN.Test"]], today=TODAY)
    assert lists["UN.Other"].read == date(2025, 3, 1)
    # The refresh reads this list itself.
    with pytest.raises(SystemExit):
        command.main(["--checked", "UN.LDC"])


def test_run_fails_when_a_list_is_due(monkeypatch, capsys):
    monkeypatch.setattr(command, "refresh", lambda *args, **kwargs: Outcome())
    monkeypatch.setattr(command, "compare_hand_kept", lambda *a, **k: Comparison())
    monkeypatch.setattr(command, "load_lists", lambda: (_snapshot(),))
    assert command.main([]) == 1
    section = capsys.readouterr().out.split("## Due for a check")[1]
    for part in ("UN.Test", "2026-03-01", URL):
        assert part in section
    # Only the lists asked for count.
    assert command.main(["--list", "UN.LDC"]) == 0


def test_command_fails_when_a_list_kept_by_hand_differs(monkeypatch, capsys):
    def compare(lists, fetch, *, today):
        difference = Difference("https://example.org", (), ("country/FRA",))
        return Comparison(differences={"NATO": difference})

    monkeypatch.setattr(command, "refresh", lambda *args, **kwargs: Outcome())
    monkeypatch.setattr(command, "compare_hand_kept", compare)
    assert command.main([]) == 1
    assert "NATO: only in the source France" in capsys.readouterr().out
    assert command.main(["--list", "UN.LDC"]) == 0
