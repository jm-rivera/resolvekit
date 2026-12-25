"""UNDP groups, from the table of composite indices of the Human Development Report."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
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
    read_columns,
    read_csv,
    year_after,
)

PAGE = "https://hdr.undp.org/data-center/documentation-and-downloads"
TABLE_LINK = r'"(https://\S+?/HDR\d\d_Composite_indices_complete_time_series\.csv)"'

_TIERS = {
    "Very High": ("VeryHigh", "Very high human development"),
    "High": ("High", "High human development"),
    "Medium": ("Medium", "Medium human development"),
    "Low": ("Low", "Low human development"),
}
_REGIONS = {
    "AS": ("AS", "Arab States"),
    "EAP": ("EAP", "East Asia and the Pacific"),
    "ECA": ("ECA", "Europe and Central Asia"),
    "LAC": ("LAC", "Latin America and the Caribbean"),
    "SA": ("SA", "South Asia"),
    "SSA": ("SSA", "Sub-Saharan Africa"),
}


def parse_human_development(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the human development groups and the developing regions."""
    (file,) = files
    year = re.search(r"/HDR(\d\d)_", file.url)
    if year is None:
        raise SourceError(f"{file.url} does not name the year of the report")
    tiers: defaultdict[str, list[MemberSnapshot]] = defaultdict(list)
    regions: defaultdict[str, list[MemberSnapshot]] = defaultdict(list)
    for iso3, country, tier, region in read_columns(
        read_csv(file, "cp1252"), ("iso3", "country", "hdicode", "region"), file
    ):
        # Rows such as ``ZZE.AS`` are the totals of the groups.
        if iso3.startswith("ZZ"):
            continue
        member = packs.member(iso3, country)
        tiers[tier].append(member)
        regions[region].append(member)

    def group_list(
        list_id: str,
        name: str,
        table: Mapping[str, tuple[str, str]],
        members: Mapping[str, list[MemberSnapshot]],
        note: str,
    ) -> ListSnapshot:
        # Countries without a group have an empty cell.
        if members.keys() - {""} != table.keys():
            raise SourceError(f"{file.url} has the groups {sorted(members)}")
        return ListSnapshot(
            id=list_id,
            publisher="UNDP",
            name=name,
            edition=f"Human Development Report 20{year[1]}",
            read=today,
            url=file.url,
            licence="CC BY 3.0 IGO",
            reuse="open",
            history_from=today,
            check_after=year_after(today),
            partition=True,
            note=note,
            groups=tuple(
                GroupSnapshot(
                    id=f"groups/{list_id}.{suffix}",
                    code=code,
                    name=group_name,
                    members=tuple(members[code]),
                )
                for code, (suffix, group_name) in table.items()
            ),
        )

    return [
        group_list(
            "UNDP.HumanDevelopment",
            "Human development groups",
            _TIERS,
            tiers,
            (
                "By the Human Development Index of the latest year in the report. "
                "Countries without an index are in no group."
            ),
        ),
        group_list(
            "UNDP.Region",
            "Developing regions",
            _REGIONS,
            regions,
            "Most developed countries are in no region.",
        ),
    ]
