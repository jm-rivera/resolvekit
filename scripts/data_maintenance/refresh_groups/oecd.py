"""OECD lists, from the code lists behind the statistics of the DAC.

The hierarchies hold codes only. Their names are in the code list ``CL_AREA_ORG``.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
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

_REST = "https://sdmx.oecd.org/public/rest"
_HIERARCHIES = f"{_REST}/hierarchicalcodelist/OECD.DCD.FSD"
RECIPIENTS = f"{_HIERARCHIES}/HCL_DACRECIPIENTS/latest"
DONORS = f"{_HIERARCHIES}/HCL_DACDONORS/latest"
NAMES = f"{_REST}/codelist/OECD.DCD.FSD/CL_AREA_ORG/latest"

_STRUCTURE = "{http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure}"
_NAME = "{http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common}Name"
_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

# Codes without a record under the OECD's code: the entity they stand for, or None.
_EXCEPTIONS = {
    "4EU001": "DAC/EUInstitutions",
    "EAC": "EastAfricanCommunity",
    "INDUS": None,
    "MKNG": None,
    "W_O": None,
}

# In the notes of both lists that have Nauru until that day.
_NAURU = (
    "Nauru is on the list until 1 January 2027, when its graduation takes effect. See "
    "footnote 4 of the list for reporting on 2026: https://www.oecd.org/content/dam/"
    "oecd/en/topics/policy-sub-issues/oda-eligibility-and-conditions/"
    "DAC-List-of-ODA-Recipients-for-reporting-2026-flows.pdf."
)

# The system in the packs that holds the codes of the OECD.
_SYSTEM = "oecd:dotstat"

_ALL_REGIONS = "DPGC"
_INCOME_GROUPS = ("LDC", "OLIC", "LMIC", "UMIC")
_FRAGILE = "FSCAC"


@dataclass(frozen=True, slots=True)
class _Hierarchy:
    """A hierarchical code list: its version, and the codes below each code."""

    id: str
    version: str
    children: dict[str, tuple[str, ...]]

    @property
    def edition(self) -> str:
        return f"Code list version {self.version}"

    @property
    def url(self) -> str:
        return f"{_HIERARCHIES}/{self.id}/{self.version}"

    def below(self, code: str) -> list[str]:
        """Return the codes that have others below them, from *code* down."""
        found = []
        for child in self.children[code]:
            if child in self.children:
                found.extend([child, *self.below(child)])
        return found

    def leaves(self, code: str) -> set[str]:
        """Return the codes at the bottom of the tree under *code*."""
        if code not in self.children:
            return {code}
        return set().union(*map(self.leaves, self.children[code]))


def parse_recipients(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the DAC regions, the list of ODA recipients and the fragility list."""
    tree = _read_hierarchy(files[0])
    names = _read_names(files[1])

    def group(group_id: str, code: str, name: str, leaves: Iterable[str]):
        return GroupSnapshot(
            id=group_id, code=code, name=name, members=_members(leaves, names, packs)
        )

    regions = []
    for code in tree.below(_ALL_REGIONS):
        leaves = tree.leaves(code)
        if code == "A5":
            # The regional totals of table DAC2A count Bermuda here as well as in
            # Northern America, where alone the code list has it.
            leaves |= tree.leaves("A2")
        regions.append(
            group(f"groups/OECD.DAC.Region.{code}", code, names[code], leaves)
        )
    recipients = set().union(*map(tree.leaves, _INCOME_GROUPS))

    return [
        _list(
            "OECD.DAC.Region",
            "DAC regions",
            tree,
            regions,
            today=today,
            note=(
                "Members are every recipient the DAC has assigned to a region, "
                "including ones that have since left the DAC List, and the lines for "
                "aid that is not split by country. Each region in the DAC2A table "
                "equals the sum of its members in every year from 1960 to 2024. "
                "Bermuda is in Northern America and in Central America and the "
                "Caribbean, as in the DAC2A totals, though the code list has it only "
                "in Northern America. Names are from the code list CL_AREA_ORG."
            ),
        ),
        _list(
            "OECD.DAC.IncomeGroup",
            "DAC List income groups",
            tree,
            [
                group(
                    f"groups/OECD.DAC.IncomeGroup.{code}",
                    code,
                    names[code],
                    tree.leaves(code),
                )
                for code in _INCOME_GROUPS
            ],
            today=today,
            partition=True,
            note=(
                "The columns of the DAC List of ODA Recipients. The DAC revises them "
                "every three years, so they lag the lists of the UN and the World Bank. "
                f"{_NAURU}"
            ),
        ),
        _list(
            "OECD.DAC.Recipients",
            "DAC List of ODA Recipients",
            tree,
            [
                GroupSnapshot(
                    id="groups/OECD.DAC.Recipients",
                    name="ODA recipients",
                    members=_members(recipients, names, packs),
                )
            ],
            today=today,
            note=f"Every country and territory in a column of the list. {_NAURU}",
        ),
        _list(
            "OECD.Fragility",
            "States of Fragility",
            tree,
            [
                group(
                    "groups/OECD.Fragility",
                    _FRAGILE,
                    names[_FRAGILE],
                    tree.leaves(_FRAGILE),
                )
            ],
            today=today,
            note="The code list does not say which edition of the report it follows.",
        ),
    ]


def parse_donors(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the DAC members and the other countries that report aid."""
    tree = _read_hierarchy(files[0])
    names = _read_names(files[1])

    def group(group_id: str, code: str) -> GroupSnapshot:
        return GroupSnapshot(
            id=group_id,
            code=code,
            name=names[code],
            members=_members(tree.leaves(code), names, packs),
        )

    return [
        _list(
            "OECD.DAC",
            "DAC members",
            tree,
            [
                group("groups/OECD.DAC", "DAC_EC"),
                group("groups/OECD.DAC.Countries", "DAC"),
            ],
            today=today,
            note=(
                "The European Union is a member, and its line in the data is EU "
                "Institutions. Romania is the committee's first Associate since 19 "
                "December 2025, and the OECD's code list counts it under the DAC, so "
                "this list does too: "
                "https://www.oecd.org/en/about/news/press-releases/2025/12/"
                "romania-joins-the-oecd-development-assistance-committee-as-its-"
                "first-associate.html."
            ),
        ),
        _list(
            "OECD.NonDAC",
            "Non-DAC providers",
            tree,
            [group("groups/OECD.NonDAC", "WXDAC")],
            today=today,
            note="Countries outside the DAC that report their aid to the OECD.",
        ),
    ]


def _list(
    list_id: str,
    name: str,
    tree: _Hierarchy,
    groups: Sequence[GroupSnapshot],
    *,
    today: date,
    note: str,
    partition: bool = False,
) -> ListSnapshot:
    return ListSnapshot(
        id=list_id,
        publisher="OECD",
        name=name,
        edition=tree.edition,
        read=today,
        url=tree.url,
        licence="CC BY 4.0",
        reuse="open",
        history_from=today,
        check_after=year_after(today),
        partition=partition,
        code_system=_SYSTEM,
        note=note,
        groups=tuple(groups),
    )


def _members(
    codes: Iterable[str], names: dict[str, str], packs: Packs
) -> tuple[MemberSnapshot, ...]:
    return tuple(
        packs.member(code, names[code], system=_SYSTEM, exceptions=_EXCEPTIONS)
        for code in sorted(codes)
    )


def _read_hierarchy(file: Download) -> _Hierarchy:
    root = ET.fromstring(file.content)
    code_list = root.find(f".//{_STRUCTURE}HierarchicalCodelist")
    if code_list is None:
        raise SourceError(f"{file.url} has no hierarchical code list")
    children: dict[str, tuple[str, ...]] = {}

    def read(node: ET.Element) -> str:
        reference = node.find(f"{_STRUCTURE}CodeID/Ref")
        if reference is None:
            raise SourceError(f"{file.url} has an entry without a code")
        below = tuple(map(read, node.findall(f"{_STRUCTURE}HierarchicalCode")))
        if below:
            children[reference.attrib["id"]] = below
        return reference.attrib["id"]

    # A code list repeats its hierarchy once per language.
    hierarchy = code_list.find(f"{_STRUCTURE}Hierarchy")
    if hierarchy is None:
        raise SourceError(f"{file.url} has no hierarchy")
    for node in hierarchy.findall(f"{_STRUCTURE}HierarchicalCode"):
        read(node)
    return _Hierarchy(code_list.attrib["id"], code_list.attrib["version"], children)


def _read_names(file: Download) -> dict[str, str]:
    root = ET.fromstring(file.content)
    return {
        code.attrib["id"]: name.text or ""
        for code in root.iter(f"{_STRUCTURE}Code")
        for name in code.findall(_NAME)
        if name.attrib.get(_LANG) == "en"
    }
