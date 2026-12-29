"""World Bank lists, from the workbooks that come with World Development Indicators.

The Bank classifies economies on 1 July for its fiscal year, which it names after
the year in which it ends. FY27 runs from 1 July 2026 to 30 June 2027. The history
workbook calls it 2026.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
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
    read_sheet,
)

PAGE = "https://datacatalog.worldbank.org/search/dataset/0037712/world-development-indicators"

# The addresses without a date serve workbooks that are years old.
INCOME_LINK = r'"contentUrl":"(\S+?/OGHIST_[\d_]+\.xlsx)"'
HISTORY_LINK = r'"contentUrl":"(\S+?/CLASS_hist_[\d_]+\.xlsx)"'
CLASS_LINK = r'"contentUrl":"(\S+?/CLASS_\d[\d_]+\.xlsx)"'

_PUBLISHER = "World Bank"
_LICENCE = "CC BY 4.0"
_FIRST_FISCAL_YEAR = 1989
_HISTORY_SHEET = "Country Analytical History"
_HISTORY_HEADER = "Bank's fiscal year:"

# Codes that no pack has under ISO3. The income workbook gives Serbia and
# Montenegro the ISO3 code that Yugoslavia had.
_EXCEPTIONS = {"CHI": None, "SUN": None, "YUG": None, "YUGf": "country/YUG"}

_INCOME = {
    "H": ("HIC", "High income"),
    "UM": ("UMC", "Upper middle income"),
    "LM": ("LMC", "Lower middle income"),
    "L": ("LIC", "Low income"),
}
_LENDING = {
    "IDA": ("IDX", "IDA only"),
    "Blend": ("IDB", "IDA blend"),
    "IBRD": ("IBD", "IBRD only"),
}
_FRAGILE = {"Yes": ("FCV", "Fragility, Conflict, and Violence (FCV) situations")}

# Groups of the ``composition`` sheet that are in a list of their own, or that copy
# the list of another publisher.
_NOT_AGGREGATES = {
    *(code for code, _ in (*_INCOME.values(), *_LENDING.values(), *_FRAGILE.values())),
    *("EMU", "EUU", "LDC", "OED"),
}


def parse_income(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the income groups of every fiscal year from ``OGHIST``."""
    (file,) = files
    rows = read_sheet(file, _HISTORY_SHEET)
    header = next((row for row in rows if _HISTORY_HEADER in row), None)
    if header is None:
        raise SourceError(
            f"{file.url} has no row {_HISTORY_HEADER!r} in the sheet {_HISTORY_SHEET!r}"
        )
    starts = {
        column: _fiscal_year_start(int(label[2:]))
        for column, label in enumerate(header)
        if isinstance(label, str) and label.startswith("FY")
    }
    history = {
        # A star marks a value that the Bank worked out for a merged country.
        (row[0], row[1]): {
            start: str(row[column] or "").rstrip("*")
            for column, start in starts.items()
        }
        for row in rows
        if row[0]
    }
    return [
        _history_list(
            "WB.IncomeGroup",
            "Income groups",
            file,
            _INCOME,
            history,
            packs=packs,
            today=today,
            partition=True,
            note=(
                "The classification in force in each fiscal year, which starts on "
                "1 July. An economy without a group was not classified. The Channel "
                "Islands, the USSR, and Serbia and Montenegro have no record in the packs."
            ),
        )
    ]


def parse_lending_and_fragility(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the lending categories and the FCV list from ``CLASS_hist``."""
    (file,) = files
    lending: defaultdict[tuple[str, str], dict[date, str]] = defaultdict(dict)
    fragile: defaultdict[tuple[str, str], dict[date, str]] = defaultdict(dict)
    columns = ("country", "country_name", "year", "fcv", "lending")
    rows = read_columns(read_sheet(file, "list"), columns, file)
    # The Bank changes the spelling of a name between years. The newest one is kept.
    names = {code: name for code, name, *_ in sorted(rows, key=lambda row: row[2])}
    for code, _, year, fcv, category in rows:
        start = date(year, 7, 1)
        # The Bank is reviewing the lending categories of the 1990s.
        if start.year >= 2000:
            lending[code, names[code]][start] = category or ""
        if start.year >= 2005:
            fragile[code, names[code]][start] = fcv or ""
    return [
        _history_list(
            "WB.LendingGroup",
            "Lending groups",
            file,
            _LENDING,
            lending,
            packs=packs,
            today=today,
            partition=True,
            note=(
                "One category per fiscal year, from 1 July. A change during a year "
                "is dated from the start of the year in which the Bank records it."
            ),
        ),
        _history_list(
            "WB.FCV",
            "Fragile and conflict-affected situations",
            file,
            _FRAGILE,
            fragile,
            packs=packs,
            today=today,
            note=(
                "From FY27 the list holds only countries in conflict. Until FY26 it "
                "also held countries with fragile institutions."
            ),
        ),
    ]


def parse_regions_and_aggregates(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the regions and the other aggregates from ``CLASS``."""
    (file,) = files
    economies = read_columns(read_sheet(file, "List of economies"), ("Region",), file)
    region_names = {region for (region,) in economies if region}
    names: dict[str, str] = {}
    members: defaultdict[str, list[MemberSnapshot]] = defaultdict(list)
    columns = ("WB_Group_Code", "WB_Group_Name", "WB_Country_Code", "WB_Country_Name")
    for code, name, country_code, country_name in read_columns(
        read_sheet(file, "composition"), columns, file
    ):
        if code:
            names[code] = name
            members[code].append(
                packs.member(country_code, country_name, exceptions=_EXCEPTIONS)
            )
    regions = [code for code, name in names.items() if name in region_names]
    if len(regions) != len(region_names):
        raise SourceError(f"{file.url}: a region has no composition")
    aggregates = [c for c in names if c not in {*regions, *_NOT_AGGREGATES}]

    notes = " ".join(str(row[0]) for row in read_sheet(file, "notes"))
    fiscal_year = re.search(r"For FY(\d\d) \(July 1", notes)
    if fiscal_year is None:
        raise SourceError(f"{file.url}: the notes do not name a fiscal year")
    published = _fiscal_year_start(int(fiscal_year[1]))

    def published_list(
        list_id: str, name: str, codes: Sequence[str], *, partition: bool, note: str
    ) -> ListSnapshot:
        return ListSnapshot(
            id=list_id,
            publisher=_PUBLISHER,
            name=name,
            edition=_edition(published),
            published=published,
            read=today,
            url=file.url,
            licence=_LICENCE,
            reuse="open",
            check_after=_next_fiscal_year(published),
            partition=partition,
            note=note,
            groups=tuple(
                GroupSnapshot(
                    id=f"groups/{list_id}.{code}",
                    code=code,
                    name=names[code],
                    members=tuple(members[code]),
                )
                for code in codes
            ),
        )

    return [
        published_list(
            "WB.Region",
            "Regions",
            regions,
            partition=True,
            note="Regions of every income level.",
        ),
        published_list(
            "WB.Aggregate",
            "Aggregates",
            aggregates,
            partition=False,
            note=(
                "The groups of World Development Indicators that no other World Bank "
                "list holds. The Bank's copies of the EU, the euro area, the OECD and "
                "the least developed countries are left out."
            ),
        ),
    ]


def _history_list(
    list_id: str,
    name: str,
    file: Download,
    groups: Mapping[str, tuple[str, str]],
    history: Mapping[tuple[str, str], Mapping[date, str]],
    *,
    packs: Packs,
    today: date,
    note: str,
    partition: bool = False,
) -> ListSnapshot:
    """Build a list from the value of each economy in each fiscal year.

    Args:
        list_id: ID of the list.
        name: Name of the list.
        file: The workbook.
        groups: Code and name of the group for each value.
        history: Value by first day of the fiscal year, by code and name of economy.
        packs: The records that codes refer to.
        today: Date of reading.
        note: Remarks on the list.
        partition: Whether an economy has one group at most.
    """
    starts = _classified_years(file, history, groups)
    members: defaultdict[str, list[MemberSnapshot]] = defaultdict(list)
    for (code, label), values in history.items():
        for value, valid_from, valid_until in _periods(values, starts):
            if value in groups:
                member = packs.member(code, label, exceptions=_EXCEPTIONS)
                members[value].append(
                    member.model_copy(
                        update={"valid_from": valid_from, "valid_until": valid_until}
                    )
                )
    published = starts[-1]
    prefix = f"groups/{list_id}"
    return ListSnapshot(
        id=list_id,
        publisher=_PUBLISHER,
        name=name,
        edition=_edition(published),
        published=published,
        read=today,
        url=file.url,
        licence=_LICENCE,
        reuse="open",
        history_from=starts[0],
        check_after=_next_fiscal_year(published),
        partition=partition,
        note=note,
        groups=tuple(
            GroupSnapshot(
                id=prefix if len(groups) == 1 else f"{prefix}.{group_code}",
                code=group_code,
                name=group_name,
                members=tuple(members[value]),
            )
            for value, (group_code, group_name) in groups.items()
        ),
    )


def _classified_years(
    file: Download,
    history: Mapping[tuple[str, str], Mapping[date, str]],
    groups: Collection[str],
) -> list[date]:
    """Return the first day of each fiscal year that puts an economy in a group.

    A workbook can have the column of the next year before its values. That year is
    left out. An empty year before the newest is an error in the file.
    """
    years = {start for values in history.values() for start in values}
    filled = {
        start
        for values in history.values()
        for start, value in values.items()
        if value in groups
    }
    if not filled:
        raise SourceError(f"{file.url} has no values in any fiscal year")
    if gaps := [_edition(start) for start in years - filled if start < max(filled)]:
        raise SourceError(f"{file.url} has no values for {', '.join(sorted(gaps))}")
    return sorted(filled)


def _periods(
    values: Mapping[date, str], starts: Sequence[date]
) -> list[tuple[str, date | None, date | None]]:
    """Join equal values of successive years into half-open periods.

    A period open at the first year has no start, because the source does not say
    when it began. A period open at the last year has no end.
    """
    periods: list[tuple[str, date | None, date | None]] = []
    opened: date | None = None
    for start, following in zip(starts, [*starts[1:], None], strict=True):
        value = values.get(start, "")
        if following is None or values.get(following, "") != value:
            periods.append((value, opened, following))
            opened = following
    return periods


def _fiscal_year_start(two_digits: int) -> date:
    """Return 1 July 1988 for 89, and 1 July 2026 for 27."""
    century = 1900 if two_digits >= _FIRST_FISCAL_YEAR % 100 else 2000
    return date(century + two_digits - 1, 7, 1)


def _edition(published: date) -> str:
    return f"FY{(published.year + 1) % 100:02}"


def _next_fiscal_year(published: date) -> date:
    return date(published.year + 1, 7, 1)
