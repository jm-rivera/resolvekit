"""Groups that World Population Prospects uses, from its workbook of locations.

The workbook also repeats groups of many other bodies as they were in 2024. Only
those whose owner gives no file that may be reused are read from it.
"""

from __future__ import annotations

import io
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date

import openpyxl

from resolvekit.builder.group_snapshots import (
    GroupSnapshot,
    ListSnapshot,
    MemberSnapshot,
)
from scripts.data_maintenance.refresh_groups.packs import Packs
from scripts.data_maintenance.refresh_groups.source import Download, SourceError

# A new edition has a new address. These three lines change together.
WORKBOOK = "https://population.un.org/wpp/assets/Excel%20Files/4_Metadata/WPP2024_F01_LOCATIONS.xlsx"
_EDITION = "World Population Prospects 2024"
_PUBLISHED = date(2024, 7, 11)
_NEXT_EDITION = date(2027, 7, 1)

_READ_FROM = f"Read from the locations of {_EDITION}, which repeats it."

_DEVELOPMENT = {
    "MoreDeveloped": (901, "More developed regions"),
    "LessDeveloped": (902, "Less developed regions"),
    "LessDevelopedExcludingLDC": (
        934,
        "Less developed regions, excluding least developed countries",
    ),
}
_COMMISSIONS = {
    "ECA": (98100, "Economic Commission for Africa"),
    "ECE": (98200, "Economic Commission for Europe"),
    "ECLAC": (98300, "Economic Commission for Latin America and the Caribbean"),
    "ESCAP": (98400, "Economic and Social Commission for Asia and the Pacific"),
}
_UNICEF_REGIONS = {
    "EAP": (2036, "East Asia and Pacific"),
    "ECA": (2029, "Europe and Central Asia"),
    "EECA": (2034, "Eastern Europe and Central Asia"),
    "WE": (2030, "Western Europe"),
    "LAC": (2031, "Latin America and Caribbean"),
    "MENA": (2037, "Middle East and North Africa"),
    "NA": (2032, "North America"),
    "SA": (2038, "South Asia"),
    "SSA": (2033, "Sub-Saharan Africa"),
    "ESA": (2039, "Eastern and Southern Africa"),
    "WCA": (2040, "West and Central Africa"),
}


def parse_locations(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the development groups, the regional commissions and UNICEF's regions."""
    (file,) = files
    workbook = openpyxl.load_workbook(
        io.BytesIO(file.content), read_only=True, data_only=True
    )
    header, *rows = workbook["Aggregation_Lists"].iter_rows(values_only=True)
    parent, iso3, name = map(header.index, ("ParentID", "ISO3Code", "LocPrintName"))
    members: defaultdict[int, list[MemberSnapshot]] = defaultdict(list)
    wanted = {
        location
        for table in (_DEVELOPMENT, _COMMISSIONS, _UNICEF_REGIONS)
        for location, _ in table.values()
    }
    for row in rows:
        if row[parent] in wanted:
            members[row[parent]].append(packs.member(row[iso3], row[name]))
    if missing := wanted - members.keys():
        raise SourceError(f"{file.url} has no members for {sorted(missing)}")

    def published_list(
        list_id: str,
        publisher: str,
        name: str,
        table: Mapping[str, tuple[int, str]],
        note: str,
    ) -> ListSnapshot:
        return ListSnapshot(
            id=list_id,
            publisher=publisher,
            name=name,
            edition=_EDITION,
            published=_PUBLISHED,
            read=today,
            url=file.url,
            licence="CC BY 3.0 IGO",
            check_after=_NEXT_EDITION,
            note=note,
            groups=tuple(
                GroupSnapshot(
                    id=f"groups/{list_id}.{suffix}",
                    name=group_name,
                    members=tuple(members[location]),
                )
                for suffix, (location, group_name) in table.items()
            ),
        )

    return [
        published_list(
            "UN.Development",
            "UN",
            "Development regions of World Population Prospects",
            _DEVELOPMENT,
            (
                "More developed regions are Europe, Northern America, Australia, New "
                "Zealand and Japan. The copy of the least developed countries is left out."
            ),
        ),
        published_list(
            "UN.RegionalCommission",
            "UN",
            "Regional commissions (from World Population Prospects)",
            _COMMISSIONS,
            (
                f"{_READ_FROM} The countries and areas that each commission covers. "
                "Member States from outside the region of ECLAC and of ESCAP, such as "
                "Spain and France, are not in it. ESCWA is left out, because the "
                "workbook only has the Arab countries, and not all are its members."
            ),
        ),
        published_list(
            "UNICEF.Region",
            "UNICEF",
            "Regions (from World Population Prospects)",
            _UNICEF_REGIONS,
            (
                f"{_READ_FROM} UNICEF's own list adds Kosovo to Europe and Central Asia "
                "and to Eastern Europe and Central Asia."
            ),
        ),
    ]
