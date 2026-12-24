"""UNCTAD's developed and developing economies, from the UNCTADstat classification."""

from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from collections.abc import Sequence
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

CLASSIFICATIONS = "https://unctadstat.unctad.org/EN/Classifications.html"
GROUPS = "https://unctadstat.unctad.org/EN/Classifications/Dim_Countries_Hierarchy_UnctadStat_All_Flat.csv"

_GROUPS = {
    "1400": ("Developing", "Developing economies"),
    "1500": ("Developed", "Developed economies"),
}

# Former economies that no pack has.
_NOT_IN_PACKS = {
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


def parse_development_status(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the developed and the developing economies."""
    page, table = files
    # The page lists its revisions from the latest to the first.
    edition = re.search(r"Classification update - (\w+ \d{4})", page.content.decode())
    if edition is None:
        raise SourceError(f"{page.url} does not name an edition")
    members: defaultdict[str, list[MemberSnapshot]] = defaultdict(list)
    for row in csv.DictReader(io.StringIO(table.content.decode("utf-8-sig"))):
        code = row["Child_Code"]
        if row["Parent_Code"] in _GROUPS and code not in _NOT_IN_PACKS:
            members[row["Parent_Code"]].append(
                packs.member(
                    code,
                    row["Child_Label"],
                    system="iso_numeric",
                    exceptions=_EXCEPTIONS,
                )
            )
    if members.keys() != _GROUPS.keys():
        raise SourceError(f"{table.url} has the groups {sorted(members)}")
    return [
        ListSnapshot(
            id="UNCTAD.DevelopmentStatus",
            publisher="UNCTAD",
            name="Development status",
            edition=edition[1],
            read=today,
            url=table.url,
            licence="CC BY 3.0 IGO",
            history_from=today,
            check_after=year_after(today),
            partition=True,
            note=(
                "Former economies are included where the packs have them: "
                "Czechoslovakia, East Germany, the Netherlands Antilles and Yugoslavia."
            ),
            groups=tuple(
                GroupSnapshot(
                    id=f"groups/UNCTAD.DevelopmentStatus.{suffix}",
                    code=code,
                    name=name,
                    members=tuple(members[code]),
                )
                for code, (suffix, name) in _GROUPS.items()
            ),
        )
    ]
