"""UNCTAD's developed and developing economies, from the UNCTADstat classification."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from datetime import date

from resolvekit.builder.group_snapshots import (
    GroupSnapshot,
    ListSnapshot,
)
from scripts.data_maintenance.refresh_groups.packs import Packs
from scripts.data_maintenance.refresh_groups.source import (
    Download,
    SourceError,
    read_columns,
    read_csv,
    year_after,
)

CLASSIFICATIONS = "https://unctadstat.unctad.org/EN/Classifications.html"
GROUPS = "https://unctadstat.unctad.org/EN/Classifications/Dim_Countries_Hierarchy_UnctadStat_All_Flat.csv"

_GROUPS = {
    "1400": ("Developing", "Developing economies"),
    "1500": ("Developed", "Developed economies"),
}

# Former economies that the lists leave out. The packs have 720, 810 and 891.
FORMER_ECONOMIES = {
    "230": "Ethiopia (...1991)",
    "280": "Federal Republic of Germany",
    "582": "Pacific Islands, Trust Territory",
    "590": "Panama, excluding Canal Zone",
    "592": "Panama, Canal Zone",
    "720": "Yemen, Democratic",
    "736": "Sudan (...2011)",
    "810": "Union of Soviet Socialist Republics",
    "886": "Yemen, Arab Republic",
    "891": "Serbia and Montenegro",
    "960": "Indonesia (...2002)",
}
_EXCEPTIONS = {"412": "country/XKS"}


def read_groups(file: Download) -> dict[str, dict[str, str]]:
    """Return the label of each area by its code, for each group of the classification."""
    groups: defaultdict[str, dict[str, str]] = defaultdict(dict)
    for group, area, label in read_columns(
        read_csv(file, "utf-8-sig"),
        ("Parent_Code", "Child_Code", "Child_Label"),
        file,
    ):
        groups[group][area] = label
    return dict(groups)


def parse_development_status(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the developed and the developing economies."""
    page, table = files
    # The page lists its revisions from the latest to the first.
    edition = re.search(r"Classification update - (\w+ \d{4})", page.content.decode())
    if edition is None:
        raise SourceError(f"{page.url} does not name an edition")
    groups = read_groups(table)
    if missing := _GROUPS.keys() - groups.keys():
        raise SourceError(f"{table.url} has no groups {sorted(missing)}")
    return [
        ListSnapshot(
            id="UNCTAD.DevelopmentStatus",
            publisher="UNCTAD",
            name="Development status",
            edition=edition[1],
            read=today,
            url=table.url,
            licence="CC BY 3.0 IGO",
            reuse="open",
            history_from=today,
            check_after=year_after(today),
            partition=True,
            note=(
                "Four former economies are included: Czechoslovakia, East Germany, the "
                "Netherlands Antilles and Yugoslavia."
            ),
            groups=tuple(
                GroupSnapshot(
                    id=f"groups/UNCTAD.DevelopmentStatus.{suffix}",
                    code=code,
                    name=name,
                    members=tuple(
                        packs.member(
                            area, label, system="iso_numeric", exceptions=_EXCEPTIONS
                        )
                        for area, label in groups[code].items()
                        if area not in FORMER_ECONOMIES
                    ),
                )
                for code, (suffix, name) in _GROUPS.items()
            ),
        )
    ]
