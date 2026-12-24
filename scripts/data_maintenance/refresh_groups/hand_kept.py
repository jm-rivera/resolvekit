"""Compare the lists kept by hand with Wikidata or an official file.

Membership of an organization is written by hand in
``src/resolvekit/builder/data/groups/``. This module finds the lists whose current
members differ from another source, so that a person can check them. It writes
nothing.

Left out are the lists that Wikidata does not hold in full: CPTPP, EEA, G24, G77,
IGAD, OECS, PIF, RCEP, SAARC and WAEMU. Their ``check_after`` says when to read the
official page.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlencode

from resolvekit.builder.group_snapshots import ListSnapshot
from scripts.data_maintenance.refresh_groups.packs import Packs
from scripts.data_maintenance.refresh_groups.source import Fetch, SourceError
from scripts.data_maintenance.refresh_groups.update import held_on

WIKIDATA_ITEMS: Mapping[str, str] = {
    "AES": "Q122624387",
    "AMU": "Q370862",
    "APEC": "Q170481",
    "ASEAN": "Q7768",
    "AU": "Q7159",
    "AndeanCommunity": "Q471690",
    "ArabLeague": "Q7172",
    "BRICS": "Q243630",
    "CARICOM": "Q205995",
    "CEMAC": "Q1940250",
    "CIS": "Q7779",
    "COMESA": "Q1165797",
    "CPLP": "Q182500",
    "CoE": "Q8908",
    "Commonwealth": "Q7785",
    "EAC": "Q337456",
    "EAEU": "Q4173083",
    "ECCAS": "Q189966",
    "ECOWAS": "Q193272",
    "EFTA": "Q166546",
    "EU": "Q458",
    "Eurozone": "Q8268",
    "G20": "Q19771",
    "G7": "Q1764511",
    "GCC": "Q217172",
    "MERCOSUR": "Q4264",
    "NATO": "Q7184",
    "OECD": "Q41550",
    "OIC": "Q47543",
    "OPEC": "Q7795",
    "OSCE": "Q81299",
    "SACU": "Q1344350",
    "SADC": "Q816706",
    "SCO": "Q485207",
    "Schengen": "Q1969730",
    "UN": "Q1065",
}

# Countries on which Wikidata and the official list disagree, checked by a person.
KNOWN_DIFFERENCES: Mapping[str, frozenset[str]] = {
    # Observer.
    "ASEAN": frozenset({"PNG"}),
    # Associate members.
    "AndeanCommunity": frozenset({"ARG", "BRA", "CHL", "PRY", "URY"}),
    # Not on the official list of members.
    "BRICS": frozenset({"BGD", "BHR", "BLR", "DZA"}),
    # Turkmenistan is an associate, and Mongolia has observed some bodies.
    "CIS": frozenset({"MNG", "TKM"}),
    # Suspended, which ends membership in our list and not in Wikidata.
    "MERCOSUR": frozenset({"VEN"}),
    # Members on the official list that Wikidata lacks.
    "OIC": frozenset({"GUY"}),
    "OSCE": frozenset({"VAT"}),
    # Observers.
    "SCO": frozenset({"AFG", "MNG"}),
    # Not on the official list of the Schengen countries.
    "Schengen": frozenset({"GIB"}),
}

# Items that hold memberships and have no ISO3 code in Wikidata.
_ITEMS_WITHOUT_ISO3 = {"Q55": "NLD", "Q756617": "DNK", "Q40362": "ESH"}

# "Member of" on the country, and "has part" on the organization. Neither is complete.
_MEMBERSHIPS = (
    "?member p:P463 ?s . ?s ps:P463 ?group .",
    "?group p:P527 ?s . ?s ps:P527 ?member .",
)
_QUERY = """SELECT ?group ?member ?iso3 ?end ?rank WHERE {{
  VALUES ?group {{ {items} }}
  {membership}
  ?s wikibase:rank ?rank .
  OPTIONAL {{ ?s pq:P582 ?end }}
  OPTIONAL {{ ?member wdt:P298 ?iso3 }}
}}"""

WTO_FILE = "https://www.wto.org/library/groupings/country_data.js"
_WTO_ROW = re.compile(r'code:"([^"]*)", joindate:.*?mbrstatus: "(\w*)"')
_WTO_CODES = {"CHT": "TWN", "EEC": "EuropeanUnion", "ROM": "ROU"}


@dataclass(frozen=True, slots=True)
class Difference:
    """Members that only one side holds, as ISO3 codes or entity IDs.

    Attributes:
        source: Address of the other source.
        only_ours: Members of the snapshot that the source does not hold.
        only_theirs: Members in the source that the snapshot does not hold.
    """

    source: str
    only_ours: tuple[str, ...]
    only_theirs: tuple[str, ...]


@dataclass(slots=True)
class Comparison:
    """The lists that differ, and the ones that could not be compared, by list ID."""

    differences: dict[str, Difference] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)


def compare_hand_kept(
    lists: Iterable[ListSnapshot], fetch: Fetch, *, today: date
) -> Comparison:
    """Compare today's members of the lists kept by hand with another source.

    Args:
        lists: The snapshots. A list that no source covers is passed over.
        fetch: Reads one address.
        today: The date of the comparison.
    """
    comparison = Comparison()
    snapshots = {snapshot.id: snapshot for snapshot in lists}
    items = {key: item for key, item in WIKIDATA_ITEMS.items() if key in snapshots}
    found: dict[str, tuple[str, set[str]]] = {}
    # Reading can fail in many ways, and none may stop the refresh.
    if items:
        try:
            members = _wikidata_members(items.values(), fetch, today)
        except Exception as error:
            why = f"{type(error).__name__}: {error}"
            comparison.failures |= dict.fromkeys(items, why)
        else:
            for list_id, item in items.items():
                url = f"https://www.wikidata.org/wiki/{item}"
                found[list_id] = url, members[item]
    if "WTO" in snapshots:
        try:
            found["WTO"] = WTO_FILE, _wto_members(fetch(WTO_FILE))
        except Exception as error:
            comparison.failures["WTO"] = f"{type(error).__name__}: {error}"

    for list_id, (source, theirs) in found.items():
        if not theirs:
            comparison.failures[list_id] = f"{source} gives no members"
            continue
        ours = _members(snapshots[list_id], today)
        known = KNOWN_DIFFERENCES.get(list_id, frozenset())
        difference = Difference(
            source,
            only_ours=tuple(sorted(ours - theirs - known)),
            only_theirs=tuple(sorted(theirs - ours - known)),
        )
        if difference.only_ours or difference.only_theirs:
            comparison.differences[list_id] = difference
    return comparison


def describe(comparison: Comparison, packs: Packs) -> list[str]:
    """Return the Markdown lines of a comparison, or nothing when all lists agree."""
    lines = []
    if comparison.differences:
        lines += ["", "## Lists kept by hand that differ", ""]
        for list_id, found in sorted(comparison.differences.items()):
            sides = [
                f"{label} {', '.join(_name(key, packs) for key in keys)}"
                for label, keys in (
                    ("only in our list", found.only_ours),
                    ("only in the source", found.only_theirs),
                )
                if keys
            ]
            lines.append(f"- {list_id}: {'; '.join(sides)} (<{found.source}>)")
    if comparison.failures:
        lines += ["", "## Lists kept by hand that could not be compared", ""]
        lines += [f"- {key}: {why}" for key, why in sorted(comparison.failures.items())]
    return lines


def _wikidata_members(
    items: Iterable[str], fetch: Fetch, today: date
) -> Mapping[str, set[str]]:
    """Return the ISO3 codes of today's members, by the item of the organization."""
    values = " ".join(f"wd:{item}" for item in items)
    members: defaultdict[str, set[str]] = defaultdict(set)
    for membership in _MEMBERSHIPS:
        query = _QUERY.format(items=values, membership=membership)
        for row in json.loads(fetch(_sparql_url(query)))["results"]["bindings"]:
            cell = {name: value["value"] for name, value in row.items()}
            item = cell["member"].rsplit("/", 1)[-1]
            iso3 = cell.get("iso3") or _ITEMS_WITHOUT_ISO3.get(item)
            ended = cell.get("end", "9999")[:10] <= today.isoformat()
            if iso3 and not ended and not cell["rank"].endswith("DeprecatedRank"):
                members[cell["group"].rsplit("/", 1)[-1]].add(iso3)
    return members


def _sparql_url(query: str) -> str:
    parameters = urlencode({"format": "json", "query": query})
    return f"https://query.wikidata.org/sparql?{parameters}"


def _wto_members(content: bytes) -> set[str]:
    rows = _WTO_ROW.findall(content.decode("latin-1"))
    if not rows:
        raise SourceError(f"{WTO_FILE} has no rows that can be read")
    return {_WTO_CODES.get(code, code) for code, status in rows if status == "MBR"}


def _members(snapshot: ListSnapshot, today: date) -> set[str]:
    (group,) = snapshot.groups
    members = held_on(group, today).values()
    if snapshot.id in WIKIDATA_ITEMS:
        # Blocs have no code that tells them from the other items in Wikidata.
        return {member.iso3 for member in members if member.iso3}
    return {member.key for member in members}


def _name(key: str, packs: Packs) -> str:
    return packs.names.get(packs.codes["iso3"].get(key, key), key)
