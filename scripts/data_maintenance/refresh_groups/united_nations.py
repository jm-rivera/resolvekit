"""United Nations lists: M.49, the SDG regions, and the groups that go with them.

The area tree of the SDG API holds them all. It adds parts of countries, former
countries and Kosovo to M.49, and without those it equals the overview page of M.49.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from resolvekit.builder.group_snapshots import (
    GroupSnapshot,
    ListSnapshot,
    MemberSnapshot,
)
from scripts.data_maintenance.refresh_groups.packs import Packs
from scripts.data_maintenance.refresh_groups.source import (
    Download,
    SourceError,
    year_after,
)

AREA_TREE = "https://unstats.un.org/sdgapi/v1/sdg/GeoArea/Tree"
REGIONAL_GROUPS = "https://www.un.org/dgacm/en/content/regional-groups"
LDC_LIST = "https://policy.desa.un.org/sites/default/files/2025-06/ldc_list.pdf"

_PUBLISHER = "UN"
_LICENCE = "United Nations terms of use"

_CONTINENTS = "World (total) by continental regions"
_SDG_REGIONS = "World (total) by SDG regions"
_LLDC = "Land Locked Developing Countries (LLDC)"
_SIDS = "Small Island Developing States (SIDS)"
_LDC = "Least Developed Countries (LDC)"

# Areas of the tree that M.49 does not list.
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

# The UN gives the year of inclusion, and General Assembly resolution 2768 (XXVI)
# of 18 November 1971 set up the first list. Years for current members are from
# LDC_LIST. Years for the others are from figure I.2 of the 2008 handbook:
# https://www.un.org/development/desa/dpad/wp-content/uploads/sites/45/publication/2008cdphandbook.pdf
_LDC_FIRST_LIST = date(1971, 11, 18)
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

_LDC_GRADUATION_YEARS = (
    "https://policy.desa.un.org/sites/default/files/2026-11/ldc-category-nov-2026_0.pdf"
)
_LDC_GRADUATION_DAYS = "https://en.wikipedia.org/wiki/Least_developed_countries"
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

# Dates still to come, from LDC_LIST. The General Assembly has moved some of them
# before, so move a line to _LDC_GRADUATED once the country has graduated.
_LDC_SCHEDULED = {
    "SLB": date(2027, 12, 13),
    "BGD": date(2029, 11, 24),
    "NPL": date(2029, 11, 24),
    "KHM": date(2029, 12, 19),
    "SEN": date(2029, 12, 19),
}


@dataclass(frozen=True, slots=True)
class _Region:
    """A region of the tree, and the name of each M.49 area in it by code."""

    code: str
    name: str
    areas: Mapping[str, str]


def parse_regions(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read M.49, the SDG regions, and the LLDC and SIDS groups."""
    trees = _read_trees(files[0], _CONTINENTS, _SDG_REGIONS, _LLDC, _SIDS)

    world, *regions = trees[_CONTINENTS]
    m49 = [_Region("001", "World", world.areas), *regions]
    by_code = {region.code: region for region in m49}
    if missing := {"019", *_NORTH_AMERICA} - by_code.keys():
        raise SourceError(f"{files[0].url} has no regions {sorted(missing)} in M.49")
    parts = [by_code[code].areas for code in _NORTH_AMERICA]
    americas = m49.index(by_code["019"])
    m49.insert(
        americas + 1,
        _Region(
            "003", "North America", {k: v for part in parts for k, v in part.items()}
        ),
    )
    # The first level below the world has the seven regions of the SDG reports.
    sdg = [
        region
        for region in trees[_SDG_REGIONS][1:]
        if region.code in {"202", "747", "062", "753", "419", "009", "513"}
    ]
    return [
        _undated_list(
            "UN.M49",
            "M.49",
            [_group("UN.M49", region, packs) for region in m49],
            today,
            note=(
                "Read from the area tree of the SDG API without the areas that M.49 "
                "does not list, such as Kosovo and parts of countries. M.49 has no "
                "entry for Taiwan. Antarctica is in the world and in no region. North "
                "America (003) is Northern America, the Caribbean and Central "
                "America, as stated in a footnote to the list."
            ),
        ),
        _undated_list(
            "UN.SDG",
            "SDG regions",
            [_group("UN.SDG", region, packs) for region in sdg],
            today,
            partition=True,
            note=(
                "The regions of the Sustainable Development Goals reports, with the "
                "areas of M.49. Antarctica is in none."
            ),
        ),
        _undated_list(
            "UN.LLDC",
            "Landlocked developing countries",
            _whole_and_parts(
                "UN.LLDC", "Landlocked developing countries", trees[_LLDC], packs
            ),
            today,
        ),
        _undated_list(
            "UN.SIDS",
            "Small island developing States",
            _whole_and_parts(
                "UN.SIDS", "Small island developing States", trees[_SIDS], packs
            ),
            today,
            note="As in M.49, which adds territories to the member States of the UN.",
        ),
    ]


def parse_least_developed(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Build the LDC list from the dates above, and check it against the tree."""
    trees = _read_trees(files[0], _CONTINENTS, _LDC)
    names = trees[_CONTINENTS][0].areas
    whole, *parts = trees[_LDC]

    def line(area: str) -> MemberSnapshot:
        member = _member(area, names, packs)
        year = _LDC_INCLUDED[member.iso3 or ""]
        return member.model_copy(
            update={
                "valid_from": max(date(year, 1, 1), _LDC_FIRST_LIST),
                "valid_until": _LDC_GRADUATED.get(member.iso3 or ""),
            }
        )

    iso3_by_area = {area: _member(area, names, packs).iso3 for area in names}
    held = _LDC_INCLUDED.keys() - _LDC_GRADUATED.keys()
    due = {iso3 for iso3, day in _LDC_SCHEDULED.items() if day <= today}
    current = {str(iso3_by_area[area]) for area in whole.areas}
    if due or held != current:
        raise SourceError(
            "the table of least developed countries needs an update. "
            f"Only in the table: {sorted(held - current)}. "
            f"Only in the SDG API: {sorted(current - held)}. "
            f"Due to have graduated: {sorted(due)}"
        )

    listed = [area for area, iso3 in iso3_by_area.items() if iso3 in _LDC_INCLUDED]
    continents = {region.name: region.areas for region in trees[_CONTINENTS]}
    groups = [
        GroupSnapshot(
            id="groups/UN.LDC",
            code=whole.code,
            name="Least developed countries",
            members=tuple(map(line, listed)),
        )
    ]
    for part in parts:
        continent = _continent(part.name)
        groups.append(
            GroupSnapshot(
                id=f"groups/UN.LDC.{continent}",
                code=part.code,
                name=part.name,
                members=tuple(
                    line(area) for area in listed if area in continents[continent]
                ),
            )
        )

    published = max(_LDC_GRADUATED.values())
    return [
        ListSnapshot(
            id="UN.LDC",
            publisher=_PUBLISHER,
            name="Least developed countries",
            edition=f"{published:%B %Y}",
            published=published,
            read=today,
            url=LDC_LIST,
            licence=_LICENCE,
            history_from=_LDC_FIRST_LIST,
            check_after=min(year_after(today), *_LDC_SCHEDULED.values()),
            note=(
                "The document is the list as of 24 November 2026, although its address "
                "names June 2025. It gives the year of inclusion, so membership starts on 1 January "
                "of that year, or with the first list on 18 November 1971. Sikkim, on "
                "that list until 1975, is left out. The years of graduation are from "
                f"{_LDC_GRADUATION_YEARS}. The days are from {_LDC_GRADUATION_DAYS}, "
                "which cites the UN announcement of each. Scheduled to graduate: "
                + ", ".join(
                    f"{packs.names[packs.codes['iso3'][iso3]]} on {day:%d %B %Y}"
                    for iso3, day in _LDC_SCHEDULED.items()
                )
                + "."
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


def _undated_list(
    list_id: str,
    name: str,
    groups: Iterable[GroupSnapshot],
    today: date,
    *,
    url: str = AREA_TREE,
    note: str | None = None,
    partition: bool = False,
) -> ListSnapshot:
    return ListSnapshot(
        id=list_id,
        publisher=_PUBLISHER,
        name=name,
        read=today,
        url=url,
        licence=_LICENCE,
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


def _whole_and_parts(
    list_id: str, name: str, regions: Sequence[_Region], packs: Packs
) -> list[GroupSnapshot]:
    """Return a group under the ID of its list, and its parts by continent."""
    whole, *parts = (_group(list_id, region, packs) for region in regions)
    return [
        whole.model_copy(update={"id": f"groups/{list_id}", "name": name}),
        *(
            part.model_copy(update={"id": f"groups/{list_id}.{_continent(part.name)}"})
            for part in parts
        ),
    ]


def _continent(name: str) -> str:
    """Return the continent in a name such as ``LLDC Africa``."""
    return name.split(maxsplit=1)[1]


def _member(area: str, names: Mapping[str, str], packs: Packs) -> MemberSnapshot:
    return packs.member(area, names[area], system="iso_numeric")


def _identifier(name: str) -> str:
    """Return a name as one word, for the ID of a new group."""
    return "".join(word[0].upper() + word[1:] for word in re.findall(r"\w+", name))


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
