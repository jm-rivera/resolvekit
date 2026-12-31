"""Regions that Our World in Data keeps, for publishers without an open file.

Its file ``regions.yml`` names the institution that defines each region. A list from
it has that institution as its publisher, and names Our World in Data in ``via``.

Left out are its copies of lists that are read from their publisher (World Bank, UN,
SDG, EU, OECD), and the IEA regions. Those lack 31 members of the UN, among them North
Korea and Afghanistan, and the IEA refuses automated reading.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import yaml

from resolvekit._core.groups import Reuse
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

REGIONS = "https://raw.githubusercontent.com/owid/etl/master/etl/steps/data/garden/regions/2023-01-01/regions.yml"

_OWN = "Our World in Data"
_CONTINENTS = ("OWID_AFR", "OWID_ASI", "OWID_EUR", "OWID_NAM", "OWID_OCE", "OWID_SAM")

# The WHO Region of the Americas has one country more than the file gives it. See
# https://www.paho.org/en/saint-vincent-and-grenadines. WHO's own data service has it,
# but the terms of that service allow use for public health purposes only.
_MISSING = {"WHO_AMR": "VCT"}

# Codes of the file that the packs hold as another ISO3 code. The record of Sudan is also
# that of the country before South Sudan became independent.
_ISO3 = {
    "OWID_CZS": "CSK",
    "OWID_GDR": "DDR",
    "OWID_KOS": "XKX",
    "OWID_SDN": "SDN",
    "OWID_SRM": "SCG",
    "OWID_USS": "SUN",
    "OWID_YGS": "YUG",
    "OWID_YPR": "YMD",
}

# Former states and parts of countries that no pack has.
_NOT_IN_PACKS = {
    "OWID_ABK": "Abkhazia",
    "OWID_AKD": "Akrotiri and Dhekelia",
    "OWID_AUH": "Austria-Hungary",
    "OWID_BAD": "Grand Duchy of Baden",
    "OWID_BAV": "Kingdom of Bavaria",
    "OWID_CYN": "Northern Cyprus",
    "OWID_DRV": "Democratic Republic of Vietnam",
    "OWID_DSI": "Kingdom of the Two Sicilies",
    "OWID_ERE": "Ethiopia (former)",
    "OWID_FPK": "Pakistan (former)",
    "OWID_GCL": "Great Colombia",
    "OWID_GFR": "West Germany",
    "OWID_KRU": "Korea (former)",
    "OWID_MOD": "Duchy of Modena and Reggio",
    "OWID_NAG": "Nagorno-Karabakh",
    "OWID_OFS": "Orange Free State",
    "OWID_PAR": "Duchy of Parma and Piacenza",
    "OWID_RCA": "Federal Republic of Central America",
    "OWID_RVN": "Republic of Vietnam",
    "OWID_SAR": "Kingdom of Sardinia",
    "OWID_SAX": "Kingdom of Saxony",
    "OWID_SEK": "Serbia excluding Kosovo",
    "OWID_SML": "Somaliland",
    "OWID_SOS": "South Ossetia",
    "OWID_TRS": "Transnistria",
    "OWID_TSC": "Grand Duchy of Tuscany",
    "OWID_WTB": "Kingdom of Wurttemberg",
    "OWID_YAR": "Yemen Arab Republic",
    "OWID_ZAN": "Zanzibar",
}


@dataclass(frozen=True, slots=True)
class _Regions:
    """One list, and the ``defined_by`` value of its regions in the file.

    ``edition`` matches the edition in a comment of the file, for the publisher whose
    edition the file gives. ``licence`` and ``reuse`` are those of the publisher. The
    licence of the file does not cover what it repeats from others.

    ``undivided`` is the ``defined_by`` value of the level above, if the publisher also
    counts a region of that level as one of this level when nothing divides it. The file
    has such a region once, at the upper level.
    """

    list_id: str
    publisher: str
    name: str
    defined_by: str
    licence: str
    reuse: Reuse
    note: str | None = None
    edition: str | None = None
    undivided: str | None = None


_GBD_ROUND = r"ghdx\.healthdata\.org/record/(gbd-\d{4})"

_LISTS = (
    _Regions(
        "EI.Region",
        "Energy Institute",
        "Regions",
        "ei",
        "No terms of reuse stated",
        "unstated",
    ),
    _Regions("Ember.Region", "Ember", "Regions", "ember", "CC BY 4.0", "open"),
    _Regions("FAO.Region", "FAO", "Regions", "fao_1", "CC BY 4.0", "open"),
    _Regions("FAO.Subregion", "FAO", "Subregions", "fao_2", "CC BY 4.0", "open"),
    _Regions(
        "IHME.SuperRegion",
        "IHME",
        "GBD super-regions",
        "ihme_gbd_1",
        "IHME terms, no commercial use without permission",
        "restricted",
        "Of the Global Burden of Disease study.",
        _GBD_ROUND,
    ),
    _Regions(
        "IHME.Region",
        "IHME",
        "GBD regions",
        "ihme_gbd_2",
        "IHME terms, no commercial use without permission",
        "restricted",
        "Of the Global Burden of Disease study. North Africa and Middle East and South "
        "Asia are regions and also super-regions.",
        _GBD_ROUND,
        undivided="ihme_gbd_1",
    ),
    _Regions("ILO.Region", "ILO", "Regions", "ilo_1", "CC BY 4.0", "open"),
    _Regions(
        "ILO.Subregion",
        "ILO",
        "Subregions",
        "ilo_2",
        "CC BY 4.0",
        "open",
        "The region Arab States has no subregions.",
    ),
    _Regions(
        "Maddison.Region",
        "Maddison Project",
        "Regions",
        "maddison",
        "CC BY 4.0",
        "open",
        "Only the 169 countries and former states in the database. Sudan is the country "
        "before South Sudan became independent.",
    ),
    _Regions(
        "Pew.Region",
        "Pew Research Center",
        "Regions",
        "pew",
        "Pew terms, reuse with credit",
        "open",
    ),
    _Regions(
        "UCDP.Region",
        "UCDP",
        "Regions",
        "ucdp",
        "CC BY 4.0",
        "open",
        "UCDP calls the region Asia and Oceania 'Asia'.",
    ),
    _Regions(
        "WHO.Region",
        "WHO",
        "Regions",
        "who",
        "WHO terms, no commercial use without permission",
        "restricted",
        "Saint Vincent and the Grenadines is added to the Americas, where the file "
        "lacks it. Names such as 'WHO African Region' are those in WHO's reports: "
        "https://github.com/WorldHealthOrganization/who-iris. Names such as 'AFRO' are "
        "the codes of WHO's regional offices: "
        "http://smart.who.int/trust/CodeSystem/WHORegionalOffices.",
    ),
    _Regions(
        "WID.Region",
        "World Inequality Database",
        "Regions",
        "wid",
        "No terms of reuse stated",
        "unstated",
    ),
)

LISTS = ("OWID.Continent", *(one.list_id for one in _LISTS))


def parse_regions(
    files: Sequence[Download], packs: Packs, today: date
) -> list[ListSnapshot]:
    """Read the regions of every publisher in the tables above."""
    (file,) = files
    entries = {entry["code"]: entry for entry in yaml.safe_load(file.content)}
    by_definition: defaultdict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for entry in entries.values():
        by_definition[entry.get("defined_by", "owid")].append(entry)

    def region_list(
        list_id: str,
        publisher: str,
        name: str,
        regions: list[GroupSnapshot],
        note: str | None,
        *,
        licence: str,
        reuse: Reuse,
        edition: str | None = None,
    ) -> ListSnapshot:
        if not regions:
            raise SourceError(f"{file.url} has no regions for {list_id}")
        return ListSnapshot(
            id=list_id,
            publisher=publisher,
            name=name,
            edition=edition,
            read=today,
            url=file.url,
            via=_OWN if publisher != _OWN else None,
            licence=licence,
            reuse=reuse,
            history_from=today,
            check_after=year_after(today),
            partition=True,
            note=note,
            groups=tuple(regions),
        )

    continents = [
        GroupSnapshot(
            id=f"groups/OWID.Continent.{_suffix(code)}",
            code=code,
            name=entries[code]["name"],
            members=tuple(
                packs.member(iso3, entries[key]["name"])
                for key, iso3 in _members(code, entries, packs)
            ),
        )
        for code in _CONTINENTS
    ]
    return [
        region_list(
            "OWID.Continent",
            _OWN,
            "Continents",
            continents,
            "Czechoslovakia, East Germany, the Netherlands Antilles, Serbia and "
            "Montenegro, South Yemen, the USSR and Yugoslavia are included. Other "
            "former states and the disputed areas of the file are left out.",
            licence="MIT",
            reuse="open",
        ),
        *(
            region_list(
                one.list_id,
                one.publisher,
                one.name,
                [
                    GroupSnapshot(
                        id=f"groups/{one.list_id}.{_suffix(entry['code'])}",
                        # The file adds the publisher, as in "Africa (ILO)".
                        name=re.sub(r" \([^()]+\)$", "", entry["name"]),
                        members=tuple(
                            MemberSnapshot(iso3=iso3)
                            for _, iso3 in _members(entry["code"], entries, packs)
                        ),
                    )
                    for entry in (
                        *by_definition[one.defined_by],
                        *(
                            above
                            for above in by_definition.get(one.undivided or "", ())
                            if not any(
                                entries[key].get("members") for key in above["members"]
                            )
                        ),
                    )
                ],
                one.note,
                licence=one.licence,
                reuse=one.reuse,
                edition=_edition(file, one.edition) if one.edition else None,
            )
            for one in _LISTS
        ),
    ]


def _members(
    code: str, entries: Mapping[str, Mapping[str, Any]], packs: Packs
) -> list[tuple[str, str]]:
    """Return the code in the file and the ISO3 code of each country in a region."""
    found: dict[str, str] = {}
    listed = entries[code]["members"]
    if missing := _MISSING.get(code):
        if missing in listed:
            raise SourceError(f"{code} has {missing} now, so remove the correction")
        listed = [*listed, missing]
    for key in listed:
        if entries[key].get("members"):
            found.update(_members(key, entries, packs))
            continue
        iso3 = _ISO3.get(key, key)
        if iso3 in packs.codes["iso3"]:
            found[key] = iso3
        elif key not in _NOT_IN_PACKS:
            raise SourceError(f"no pack has {key!r}, a member of {code}")
    # Most regions list Sudan next to the former Sudan.
    return [
        (key, iso3) for key, iso3 in found.items() if key == iso3 or iso3 not in found
    ]


def _edition(file: Download, pattern: str) -> str:
    """Return ``GBD 2023`` for a comment with ``gbd-2023``."""
    found = re.search(pattern, file.content.decode())
    if found is None:
        raise SourceError(f"{file.url} has no comment that matches {pattern}")
    return found[1].upper().replace("-", " ")


def _suffix(code: str) -> str:
    """Return ``NSWE`` for ``ILO_NSWE``."""
    return code.split("_", maxsplit=1)[1]
