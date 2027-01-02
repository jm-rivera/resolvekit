"""United Nations lists: M.49, the SDG regions, and the groups that go with them.

The UN publishes M.49 on a site whose terms allow personal, non-commercial use only.
Two other files of the UN repeat it under CC BY 3.0 IGO, and the open lists are read
from those: the classification of UNCTAD has every region except the parts of Oceania,
and the locations of World Population Prospects have those. The corrections below make
the copies equal to M.49, and each one fails once a copy no longer needs it.

The regional groups have no open copy, and neither does the group of small island
developing States in M.49. They are read from the site of the UN and from the area
tree of the SDG API. UNCTAD has an open copy of the small island developing States of
the UN-OHRLLS, which are other areas.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import TypedDict

from resolvekit._core.groups import Reuse
from resolvekit.builder.group_snapshots import (
    GroupSnapshot,
    ListSnapshot,
    MemberSnapshot,
)
from scripts.data_maintenance.refresh_groups.packs import Packs
from scripts.data_maintenance.refresh_groups.population_prospects import (
    WORKBOOK,
    read_locations,
)
from scripts.data_maintenance.refresh_groups.source import (
    Download,
    SourceError,
    year_after,
)
from scripts.data_maintenance.refresh_groups.unctad import (
    FORMER_ECONOMIES,
    GROUPS,
    read_groups,
)

AREA_TREE = "https://unstats.un.org/sdgapi/v1/sdg/GeoArea/Tree"
REGIONAL_GROUPS = "https://www.un.org/dgacm/en/content/regional-groups"

_PUBLISHER = "UN"

# The regions of M.49 with the code of the same region at UNCTAD, from the top down.
# None marks a region that the parser puts together.
_M49 = (
    ("001", "World", "0000"),
    ("002", "Africa", "5100"),
    ("202", "Sub-Saharan Africa", "5120"),
    ("014", "Eastern Africa", "5121"),
    ("017", "Middle Africa", "5122"),
    ("018", "Southern Africa", "5123"),
    ("011", "Western Africa", "5124"),
    ("015", "Northern Africa", "5110"),
    ("019", "Americas", "5200"),
    ("003", "North America", None),
    ("419", "Latin America and the Caribbean", "5220"),
    ("029", "Caribbean", "5221"),
    ("013", "Central America", "5222"),
    ("005", "South America", "5223"),
    ("021", "Northern America", "5210"),
    ("142", "Asia", "5300"),
    ("145", "Western Asia", "5340"),
    ("143", "Central Asia", "5310"),
    ("034", "Southern Asia", "5320"),
    ("030", "Eastern Asia", "5330"),
    ("035", "South-Eastern Asia", "5350"),
    ("009", "Oceania", "5500"),
    ("054", "Melanesia", None),
    ("057", "Micronesia", None),
    ("061", "Polynesia", None),
    ("053", "Australia and New Zealand", None),
    ("150", "Europe", "5400"),
    ("151", "Eastern Europe", "5410"),
    ("154", "Northern Europe", "5420"),
    ("039", "Southern Europe", "5430"),
    ("155", "Western Europe", "5440"),
)
_SDG = (
    ("202", "Sub-Saharan Africa", "5120"),
    ("747", "Northern Africa and Western Asia", "5705"),
    ("062", "Central and Southern Asia", "5703"),
    ("753", "Eastern and South-Eastern Asia", "5704"),
    ("419", "Latin America and the Caribbean", "5220"),
    ("009", "Oceania", "5500"),
    ("513", "Europe and Northern America", "5702"),
)
_LLDC_PARTS = (
    ("923", "Africa"),
    ("924", "Americas"),
    ("925", "Asia"),
    ("926", "Europe"),
)
_LDC_PARTS = (
    ("927", "Africa"),
    ("928", "Americas"),
    ("929", "Asia"),
    ("930", "Oceania"),
)
_UNCTAD_LLDC = "1620"
_UNCTAD_LDC = "1610"
_UNCTAD_SIDS = "1640"
_UNCTAD_AUSTRALIA_AND_NEW_ZEALAND = "5520"

# Areas that UNCTAD adds to M.49, besides former economies.
_ADDED_BY_UNCTAD = {
    "0000u": "World n.e.s.",
    "080": "British Antarctic Territory",
    "158": "China, Taiwan Province of",
    "200": "Czechoslovakia",
    "278": "Democratic Republic of Germany",
    "412": "Kosovo",
    "530": "Netherlands Antilles",
    "536": "Neutral zone",
    "837": "Bunkers, ship stores",
    "838": "Free zones",
    "839": "Confidential information and differences",
    "890": "Yugoslavia, Soc. Fed. Rep. of",
}

# UNCTAD puts Cyprus (196) in Europe. M.49 has it in Western Asia, and so do the
# locations of World Population Prospects.
_CYPRUS = "196"
_CYPRUS_AT_UNCTAD = ("5400", "5430", "5702")
_CYPRUS_IN_M49 = ("5300", "5340", "5705")

# The parts of Oceania by their code in World Population Prospects, with an area that
# is in the part and that the workbook leaves out. Unicode's copy of M.49 has the
# places of both: https://www.unicode.org/cldr/charts/latest/supplemental/territory_containment_un_m_49.html
_PARTS_OF_OCEANIA: Mapping[str, tuple[int, tuple[str, ...]]] = {
    "054": (928, ()),
    "057": (954, ("581",)),
    "061": (957, ("612",)),
}

# Names of M.49 that UNCTAD shortens or has in an earlier form.
_NAMES = {
    "044": "Bahamas (The)",
    "180": "Democratic Republic of the Congo",
    "344": "China, Hong Kong Special Administrative Region",
    "408": "Democratic People's Republic of Korea",
    "418": "Lao People's Democratic Republic",
    "446": "China, Macao Special Administrative Region",
    "520": "Naoero",
    "663": "Saint Martin (French Part)",
    "826": "United Kingdom of Great Britain and Northern Ireland",
    "862": "Venezuela (Bolivarian Republic of)",
}

_CONTINENTS = "World (total) by continental regions"
_SIDS = "Small Island Developing States (SIDS)"

# Areas of the area tree that M.49 does not list.
_NOT_IN_M49 = {
    "158": "Other non-specified areas in Eastern Asia",
    "369": "Iraq (Central Iraq)",
    "370": "Iraq (Kurdistan Region)",
    "412": "Kosovo",
    "530": "Netherlands Antilles [former]",
    "655": "Ascension",
    "680": "Sark",
    "736": "Sudan [former]",
    "827": "United Kingdom (England and Wales)",
    "828": "United Kingdom (Northern Ireland)",
    "829": "United Kingdom (Scotland)",
    "830": "Channel Islands",
    "835": "United Republic of Tanzania (Mainland)",
    "836": "United Republic of Tanzania (Zanzibar)",
    "890": "Yugoslavia [former]",
    "891": "Serbia and Montenegro [former]",
    "99041": "Belgium and Luxembourg",
}

# A footnote to M.49 gives North America (003) as these three regions.
_NORTH_AMERICA = ("021", "029", "013")

# Names on the page of the regional groups that differ from M.49.
_OTHER_NAMES = {"netherlands": "528"}

# General Assembly resolution 2768 (XXVI) of 18 November 1971 set up the first list, and
# later ones added countries. The list counts each from the start of its year.
_LDC_FIRST_LIST = date(1971, 11, 18)
_LDC_INCLUSIONS = (
    "A/RES/2768(XXVI), 3487(XXX), 32/92, 32/99, 36/217, 37/133, 40/233, 41/186, 46/206, "
    "49/133, 58/112 and 67/136, General Assembly decisions 42/428, 43/431 and 45/437, "
    "and Economic and Social Council resolution 2000/34"
)
_LDC_INCLUDED = {
    iso3: year
    for year, countries in {
        1971: (
            *("AFG", "BDI", "BEN", "BFA", "BTN", "BWA", "ETH", "GIN", "HTI", "LAO"),
            *("LSO", "MDV", "MLI", "MWI", "NER", "NPL", "RWA", "SDN", "SOM", "TCD"),
            *("TZA", "UGA", "WSM", "YEM"),
        ),
        1975: ("BGD", "CAF", "GMB"),
        1977: ("COM", "CPV"),
        1981: ("GNB",),
        1982: ("DJI", "GNQ", "SLE", "STP", "TGO"),
        1985: ("VUT",),
        1986: ("KIR", "MRT", "TUV"),
        1987: ("MMR",),
        1988: ("MOZ",),
        1990: ("LBR",),
        1991: ("COD", "KHM", "MDG", "SLB", "ZMB"),
        1994: ("AGO", "ERI"),
        2000: ("SEN",),
        2003: ("TLS",),
        2012: ("SSD",),
    }.items()
    for iso3 in countries
}

# The members of the UN-OHRLLS were read on this day for World Population Prospects 2024,
# which has the same areas as UNCTAD.
_OHRLLS_READ = date(2024, 5, 8)

_LDC_GRADUATIONS = (
    "A/RES/49/133, 59/210, 60/33, 62/97, 64/295, 68/18, 70/78, 73/133 and 76/8"
)
_LDC_GRADUATED = {
    "BWA": date(1994, 12, 19),
    "CPV": date(2007, 12, 20),
    "MDV": date(2011, 1, 1),
    "WSM": date(2014, 1, 1),
    "GNQ": date(2017, 6, 4),
    "VUT": date(2020, 12, 4),
    "BTN": date(2023, 12, 13),
    "STP": date(2024, 12, 13),
    "LAO": date(2026, 11, 24),
}

# A former State on the list, which UNCTAD's copy leaves out. It was included in 1975 and
# became part of Yemen.
_LDC_FORMER = MemberSnapshot(iso3="YMD").model_copy(
    update={"valid_from": date(1975, 1, 1), "valid_until": date(1990, 5, 22)}
)

# Dates still to come, which end the lines. The General Assembly has moved some of
# them before, so move a line to _LDC_GRADUATED once the country has graduated.
_LDC_SCHEDULE = "A/RES/77/323, 79/230 and 81/8"
_LDC_SCHEDULED = {
    "SLB": date(2027, 12, 13),
    "BGD": date(2029, 11, 24),
    "NPL": date(2029, 11, 24),
    "KHM": date(2029, 12, 19),
    "SEN": date(2029, 12, 19),
}


@dataclass(frozen=True, slots=True)
class _Region:
    """A region, and the name of each M.49 area in it by code."""

    code: str
    name: str
    areas: Mapping[str, str]


def parse_regions(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read M.49, the SDG regions and the LLDC group."""
    classification, locations = files
    areas = _read_unctad(classification)
    m49 = [
        _Region(code, name, areas[unctad] if unctad else {})
        for code, name, unctad in _M49
    ]
    by_code = {region.code: region.areas for region in m49}
    by_code["003"] = {
        area: name for code in _NORTH_AMERICA for area, name in by_code[code].items()
    }
    by_code |= _read_parts_of_oceania(by_code["009"], locations)
    if (
        missing := areas[_UNCTAD_AUSTRALIA_AND_NEW_ZEALAND].keys()
        - by_code["053"].keys()
    ):
        raise SourceError(
            f"{classification.url} has {sorted(missing)} in Australia and New Zealand, "
            f"and {locations.url} has them in another part of Oceania"
        )
    m49 = [replace(region, areas=by_code[region.code]) for region in m49]
    return [
        _undated_list(
            "UN.M49",
            "M.49",
            [_group("UN.M49", region, packs) for region in m49],
            today,
            note=(
                "Read from the classification of UNCTAD without what M.49 does not "
                "list: former economies, Kosovo and Taiwan. Two regions differ there "
                f"and follow M.49. Cyprus is in Western Asia, as in {WORKBOOK}. The "
                "external territories of Australia are with Australia and New Zealand. "
                "Melanesia, Micronesia and Polynesia are from that workbook, and the "
                "places of the United States Minor Outlying Islands and Pitcairn from "
                "https://www.unicode.org/cldr/charts/latest/supplemental/"
                "territory_containment_un_m_49.html. Antarctica is in the world and in "
                "no region. North America (003) is Northern America, the Caribbean and "
                "Central America, as stated in a footnote to the list."
            ),
            **_AT_UNCTAD,
        ),
        _undated_list(
            "UN.SDG",
            "SDG regions",
            [
                _group("UN.SDG", _Region(code, name, areas[unctad]), packs)
                for code, name, unctad in _SDG
            ],
            today,
            partition=True,
            note=(
                "The regions of the Sustainable Development Goals reports, with the "
                "areas of M.49. Antarctica is in none. The copy that was read has "
                "Cyprus in Europe and Northern America. It is in Northern Africa and "
                "Western Asia here, because M.49 has it in Western Asia."
            ),
            **_AT_UNCTAD,
        ),
        _undated_list(
            "UN.LLDC",
            "Landlocked developing countries",
            [
                _whole(
                    "UN.LLDC",
                    _Region(
                        "432", "Landlocked developing countries", areas[_UNCTAD_LLDC]
                    ),
                    packs,
                ),
                *(
                    _part("UN.LLDC", code, "LLDC", continent, found, packs)
                    for code, continent in _LLDC_PARTS
                    if (found := _within(areas[_UNCTAD_LLDC], m49, continent))
                ),
            ],
            today,
            **_AT_UNCTAD,
        ),
    ]


def parse_small_islands(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the SIDS group from the area tree."""
    whole, *parts = _read_trees(files[0], _SIDS)[_SIDS]
    name = "Small island developing States"
    return [
        _undated_list(
            "UN.SIDS",
            name,
            [
                _whole("UN.SIDS", replace(whole, name=name), packs),
                *(
                    _group("UN.SIDS", part, packs).model_copy(
                        update={
                            "id": f"groups/UN.SIDS.{part.name.split(maxsplit=1)[1]}"
                        }
                    )
                    for part in parts
                ),
            ],
            today,
            note="As in M.49, which adds territories to the member States of the UN.",
        ),
    ]


def parse_ohrlls_small_islands(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the small island developing States of the UN-OHRLLS from UNCTAD's copy."""
    (file,) = files
    name = "Small island developing States"
    region = _Region(_UNCTAD_SIDS, name, _read_unctad(file)[_UNCTAD_SIDS])
    return [
        ListSnapshot(
            id="OHRLLS.SIDS",
            publisher="UN-OHRLLS",
            name=name,
            read=today,
            **_AT_UNCTAD,
            history_from=_OHRLLS_READ,
            check_after=year_after(today),
            note=(
                "The member States of the UN and the associate members of its regional "
                "commissions, as in https://www.un.org/ohrlls/content/list-sids. The "
                "list of M.49 (UN.SIDS) lacks Bermuda, the Cayman Islands, Guadeloupe, "
                "Martinique and the Turks and Caicos Islands, and adds Bonaire, Sint "
                "Eustatius and Saba. The list answers from the day on which World "
                "Population Prospects 2024 read the same members."
            ),
            groups=(
                _whole("OHRLLS.SIDS", region, packs).model_copy(
                    update={"code": None, "names": ("SIDS",)}
                ),
            ),
        )
    ]


def parse_least_developed(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Build the LDC list from the dates above, and check it against UNCTAD's copy."""
    (file,) = files
    areas = _read_unctad(file)
    names = areas["0000"]
    ends = _LDC_GRADUATED | _LDC_SCHEDULED

    def line(area: str) -> MemberSnapshot:
        member = _member(area, names, packs)
        year = _LDC_INCLUDED[member.iso3 or ""]
        return member.model_copy(
            update={
                "valid_from": max(date(year, 1, 1), _LDC_FIRST_LIST),
                "valid_until": ends.get(member.iso3 or ""),
            }
        )

    iso3_by_area = {area: _member(area, names, packs).iso3 for area in names}
    held = _LDC_INCLUDED.keys() - _LDC_GRADUATED.keys()
    due = {iso3 for iso3, day in _LDC_SCHEDULED.items() if day <= today}
    # UNCTAD can keep a country for some time after it has graduated.
    current = {str(iso3_by_area[area]) for area in areas[_UNCTAD_LDC]}
    current -= _LDC_GRADUATED.keys()
    if due or held != current:
        raise SourceError(
            "the table of least developed countries needs an update. "
            f"Only in the table: {sorted(held - current)}. "
            f"Only at UNCTAD: {sorted(current - held)}. "
            f"Due to have graduated: {sorted(due)}"
        )

    listed = [area for area, iso3 in iso3_by_area.items() if iso3 in _LDC_INCLUDED]
    continents = {name: areas[unctad] for _, name, unctad in _M49 if unctad}
    groups = [
        GroupSnapshot(
            id="groups/UN.LDC",
            code="199",
            name="Least developed countries",
            members=(*map(line, listed), _LDC_FORMER),
        ),
        *(
            GroupSnapshot(
                id=f"groups/UN.LDC.{continent}",
                code=code,
                name=f"LDC {continent}",
                members=(
                    *(line(area) for area in listed if area in continents[continent]),
                    *([_LDC_FORMER] if continent == "Asia" else ()),
                ),
            )
            for code, continent in _LDC_PARTS
        ),
    ]
    published = max(_LDC_GRADUATED.values())
    return [
        ListSnapshot(
            id="UN.LDC",
            publisher=_PUBLISHER,
            name="Least developed countries",
            edition=f"{published:%B %Y}",
            published=published,
            read=today,
            **_AT_UNCTAD,
            history_from=_LDC_FIRST_LIST,
            check_after=min(year_after(today), *_LDC_SCHEDULED.values()),
            note=(
                "The members are those that UNCTAD has, without the countries that have "
                "graduated since. South Yemen is listed until its union with Yemen. "
                "Membership starts on 1 January of the year of inclusion, or with the "
                "first list on 18 November 1971. Sikkim, on that "
                f"list until 1975, is left out. The years of inclusion are in "
                f"{_LDC_INCLUSIONS}. The days of graduation are in {_LDC_GRADUATIONS}. "
                "Resolutions are at https://docs.un.org/. The graduations still to "
                f"come are scheduled under {_LDC_SCHEDULE}."
            ),
            groups=tuple(groups),
        )
    ]


def parse_regional_groups(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the regional groups of member States from the page of the DGACM."""
    page, tree = files
    names = _read_trees(tree, _CONTINENTS)[_CONTINENTS][0].areas
    areas = {name.casefold(): code for code, name in names.items()} | _OTHER_NAMES
    groups = []
    for table in re.findall(r"<table.*?</table>", page.content.decode(), re.DOTALL):
        heading, *cells = [
            " ".join(html.unescape(re.sub(r"<[^>]+>", "", cell)).split()).rstrip("*")
            for cell in re.findall(r"<(?:h2|td)\b.*?</(?:h2|td)>", table, re.DOTALL)
        ]
        states = [cell for cell in cells if cell]
        unknown = [state for state in states if state.casefold() not in areas]
        if unknown:
            raise SourceError(f"{page.url}: no M.49 area is named {unknown}")
        groups.append(
            GroupSnapshot(
                id=f"groups/UN.RegionalGroup.{_identifier(heading)}",
                name=heading,
                members=tuple(
                    _member(areas[state.casefold()], names, packs) for state in states
                ),
            )
        )
    if not groups:
        raise SourceError(f"{page.url} has no tables")
    return [
        _undated_list(
            "UN.RegionalGroup",
            "Regional groups of Member States",
            groups,
            today,
            url=REGIONAL_GROUPS,
            note=(
                "Türkiye takes part in two groups, and counts in the Western European "
                "one for elections. The United States is in no group, and counts in "
                "the Western European one for elections."
            ),
        )
    ]


class _Terms(TypedDict):
    """Where a list was read, and the terms of that source."""

    url: str
    via: str | None
    licence: str
    reuse: Reuse


_AT_UNCTAD = _Terms(url=GROUPS, via="UNCTAD", licence="CC BY 3.0 IGO", reuse="open")


def _undated_list(
    list_id: str,
    name: str,
    groups: Iterable[GroupSnapshot],
    today: date,
    *,
    url: str = AREA_TREE,
    via: str | None = None,
    licence: str = "UN terms, personal and non-commercial use",
    reuse: Reuse = "restricted",
    note: str | None = None,
    partition: bool = False,
) -> ListSnapshot:
    return ListSnapshot(
        id=list_id,
        publisher=_PUBLISHER,
        name=name,
        read=today,
        url=url,
        via=via,
        licence=licence,
        reuse=reuse,
        history_from=today,
        check_after=year_after(today),
        partition=partition,
        note=note,
        groups=tuple(groups),
    )


def _group(list_id: str, region: _Region, packs: Packs) -> GroupSnapshot:
    return GroupSnapshot(
        id=f"groups/{list_id}.{_identifier(region.name)}",
        code=region.code,
        name=region.name,
        members=tuple(_member(area, region.areas, packs) for area in region.areas),
    )


def _whole(list_id: str, region: _Region, packs: Packs) -> GroupSnapshot:
    """Return the group that has the ID of its list."""
    return _group(list_id, region, packs).model_copy(update={"id": f"groups/{list_id}"})


def _part(
    list_id: str,
    code: str,
    short: str,
    continent: str,
    areas: Mapping[str, str],
    packs: Packs,
) -> GroupSnapshot:
    """Return the members of a list on one continent, such as ``LLDC Africa``."""
    region = _Region(code, f"{short} {continent}", areas)
    return _group(list_id, region, packs).model_copy(
        update={"id": f"groups/{list_id}.{continent}"}
    )


def _within(
    areas: Mapping[str, str], regions: Iterable[_Region], name: str
) -> dict[str, str]:
    """Return the areas that a region of M.49 has too."""
    (region,) = (one for one in regions if one.name == name)
    return {area: text for area, text in areas.items() if area in region.areas}


def _member(area: str, names: Mapping[str, str], packs: Packs) -> MemberSnapshot:
    return packs.member(area, names[area], system="iso_numeric")


def _identifier(name: str) -> str:
    """Return a name as one word, for the ID of a new group."""
    return "".join(word[0].upper() + word[1:] for word in re.findall(r"\w+", name))


def _read_unctad(file: Download) -> dict[str, dict[str, str]]:
    """Return the areas of M.49 in each group of UNCTAD, with Cyprus where M.49 has it."""
    left_out = FORMER_ECONOMIES.keys() | _ADDED_BY_UNCTAD.keys()
    groups = {
        group: {
            area: _NAMES.get(area, label)
            for area, label in members.items()
            if area not in left_out
        }
        for group, members in read_groups(file).items()
    }
    needed = {
        *(unctad for *_, unctad in (*_M49, *_SDG) if unctad),
        *(_UNCTAD_LLDC, _UNCTAD_LDC, _UNCTAD_SIDS),
        _UNCTAD_AUSTRALIA_AND_NEW_ZEALAND,
    }
    if missing := needed - groups.keys():
        raise SourceError(f"{file.url} has no groups {sorted(missing)}")
    if any(_CYPRUS not in groups[group] for group in _CYPRUS_AT_UNCTAD):
        raise SourceError(f"{file.url} has moved Cyprus, so remove the correction")
    for group in _CYPRUS_IN_M49:
        groups[group][_CYPRUS] = groups["0000"][_CYPRUS]
    for group in _CYPRUS_AT_UNCTAD:
        del groups[group][_CYPRUS]
    return groups


def _read_parts_of_oceania(
    oceania: Mapping[str, str], file: Download
) -> dict[str, dict[str, str]]:
    """Return the four parts of Oceania. The fourth has what the others leave."""
    located = read_locations(file)
    parts = {}
    rest = dict(oceania)
    for code, (location, omitted) in _PARTS_OF_OCEANIA.items():
        listed = located[location]
        if known := listed & {*omitted}:
            raise SourceError(f"{file.url} has {sorted(known)} now, so remove it here")
        areas = {*listed, *omitted}
        if unknown := areas - rest.keys():
            raise SourceError(f"{file.url} has {sorted(unknown)} in Oceania")
        parts[code] = {area: rest.pop(area) for area in oceania if area in areas}
    return {**parts, "053": rest}


def _read_trees(file: Download, *names: str) -> dict[str, list[_Region]]:
    """Return the regions of each named tree, from the top down."""
    trees = {
        root["geoAreaName"].strip(): list(_read_regions(root))
        for root in json.loads(file.content)
        if root["geoAreaName"].strip() in names
    }
    if missing := [name for name in names if name not in trees]:
        raise SourceError(f"{file.url} has no tree {', '.join(map(repr, missing))}")
    return trees


def _read_regions(node: dict) -> Iterable[_Region]:
    if node["children"]:
        yield _Region(_code(node), node["geoAreaName"].strip(), _read_areas(node))
        for child in node["children"]:
            yield from _read_regions(child)


def _read_areas(node: dict) -> dict[str, str]:
    if not node["children"]:
        code = _code(node)
        return {} if code in _NOT_IN_M49 else {code: node["geoAreaName"].strip()}
    areas: dict[str, str] = {}
    for child in node["children"]:
        areas |= _read_areas(child)
    return areas


def _code(node: dict) -> str:
    return f"{int(node['geoAreaCode']):03}"
