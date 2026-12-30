"""Shared module catalog for presets, package metadata, and dependency mapping."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from functools import lru_cache

from resolvekit._core.linking.retired import retired_ids
from resolvekit.builder.models import (
    BuildOptions,
    BuildPlan,
    EntityFilter,
    ModuleRecipe,
)

GEO_MAX_ADMIN_DEPTH = 6


class DistributionStrategy(Enum):
    """How a data module is distributed to end users."""

    BUNDLED = "bundled"
    REMOTE = "remote"


# Curated by hand. Add a module when its built sqlite reliably exceeds 15 MB.
REMOTE_MODULE_IDS: frozenset[str] = frozenset(
    {
        "geo.admin1",
        "geo.admin2",
        "geo.admin3",
        "geo.admin4",
        "geo.admin5",
        "geo.cities",
    }
)


# UN statistics records (undata-geo) of an organization that is not an OECD donor.
# Data Commons gives them the type of a statistical region. The build moves them to
# org.institutions and keeps their ID. The records of the donors are in
# _core/linking/data/retired_ids.json instead, because they join the donor record.
# The records of member states, such as "World Health Organization (WHO) Member
# States: Africa", are areas and stay in geo.regions.
UN_STATISTICS_INSTITUTIONS: tuple[str, ...] = (
    "undata-geo/G00600010",  # ESCAP
    "undata-geo/G00600030",  # ECA
    "undata-geo/G00600050",  # ECLAC
    "undata-geo/G00600110",  # FAO International Centers
    "undata-geo/G00600120",  # FAO Regional Centers
    "undata-geo/G00600130",  # FAO Regional Office for Asia and the Pacific
    "undata-geo/G00600210",  # ICAO
    "undata-geo/G00600500",  # WIPO
    "undata-geo/G00600600",  # WMO
    "undata-geo/G00600800",  # IMO
    "undata-geo/G00601000",  # ITU
    "undata-geo/G00601200",  # UNCHS (Habitat)
    "undata-geo/G00601600",  # UNDRO
    "undata-geo/G00601700",  # UNESCO
    "undata-geo/G00602100",  # UNITAR
    "undata-geo/G00602400",  # UNU
    "undata-geo/G00602500",  # UPU
    "undata-geo/G00700100",  # Bank for International Settlements
    "undata-geo/G00700300",  # World Bank
)


# Records in geo.regions of a body that countries set up or join. Data Commons gives
# them the type of a statistical region, because UN statistics report on their members.
# The build gives them the type geo.organization and leaves them in geo.regions, so that
# domain="org" finds them too. Each comment says what the body is. The build does not set
# the type back for an ID that you remove here: set it to geo.region in the pack.
#
# The name of the record decides. It is here if the name is that of an organization, a
# community, a union, a common market or a forum, or if groups.yaml has the same group as
# a geo.organization. These stay areas:
# - an agreement, a treaty or a trade area, which stands for the countries in it: GATT,
#   NAFTA, AFTA, the Preferential Trade Area, the Bangkok Agreement, the Lomé Convention,
#   the Patent Cooperation Treaty and the Yaoundé Treaty States
# - a list of members or part of one, such as "World Health Organization (WHO) Member
#   States: Africa", "Extra-European Union 28" and "Development Assistance Committee
#   Members"
# - the World Food Conference, a meeting, and the West Indies Associated States, a status
INTERGOVERNMENTAL_BODIES: tuple[str, ...] = (
    "EastAfricanCommunity",  # EAC, community set up by a treaty of 1999
    "GroupOf7",  # the same group as groups/G7
    "undata-geo/G00500010",  # OAPI, patent office of 17 African states
    "undata-geo/G00500020",  # ARIPO, patent office set up by the Lusaka Agreement
    "undata-geo/G00500030",  # Andean Common Market, now the Andean Community
    "undata-geo/G00500040",  # Andean Integration Group, a name of the same body
    "undata-geo/G00500050",  # League of Arab States, set up by its pact of 1945
    "undata-geo/G00500060",  # Arab Maghreb Union, set up by a treaty of 1989
    "undata-geo/G00500080",  # APEC, a forum of economies with a secretariat
    "undata-geo/G00500110",  # Benelux Economic Union, now the Benelux Union
    "undata-geo/G00500120",  # BRICS, the same group as groups/BRICS
    "undata-geo/G00500130",  # CARICOM, set up by the Treaty of Chaguaramas
    "undata-geo/G00500140",  # Central American Common Market, set up by a treaty
    "undata-geo/G00500150",  # COCESNA, corporation set up by a convention of 1960
    "undata-geo/G00500159",  # COMESA, set up by a treaty of 1993
    "undata-geo/G00500160",  # Commonwealth of Independent States, has a charter
    "undata-geo/G00500180",  # Gulf Cooperation Council, has a charter
    "undata-geo/G00500190",  # CMEA (Comecon), council founded in 1949, ended in 1991
    "undata-geo/G00500200",  # DAC, the same group as groups/OECD.DAC
    "undata-geo/G00500220",  # EMCCA (CEMAC), set up by a treaty of 1994
    "undata-geo/G00500240",  # CEPGL, community set up by a convention of 1976
    "undata-geo/G00500250",  # ECOWAS, set up by the Treaty of Lagos
    "undata-geo/G00500260",  # EAPO, set up by the Eurasian Patent Convention
    "undata-geo/G00500290",  # EFTA, set up by the Stockholm Convention
    "undata-geo/G00500300",  # European Patent Office, an organ of its organization
    "undata-geo/G00500320",  # EU27, a membership of the EU, as groups/EU27_2007 is
    "undata-geo/G00500330",  # EU28, the same group as groups/EU28
    "undata-geo/G00500410",  # LAIA (ALADI), set up by the 1980 Treaty of Montevideo
    "undata-geo/G00500430",  # Mano River Union, set up by a declaration of 1973
    "undata-geo/G00500450",  # OECS, set up by the Treaty of Basseterre
    "undata-geo/G00500460",  # OIC, now the Organisation of Islamic Cooperation
    "undata-geo/G00500500",  # SAARC, has a charter
    "undata-geo/G00500510",  # SPEC, now the Pacific Islands Forum Secretariat
    "undata-geo/G00500520",  # South Pacific Commission, now the Pacific Community
    "undata-geo/G00500530",  # SACU, a customs union set up by an agreement
    "undata-geo/G00500560",  # WAEC (CEAO), community set up by a treaty of 1973
)


# IDs of a released package that stand for no entity and have no replacement. The
# build leaves them out, and scripts.release.check_retention accepts that they are
# gone. An ID that moved or that another record replaces does not belong here.
REMOVED_ENTITY_IDS: tuple[str, ...] = (
    # Values for a missing party in the FEC code list.
    "politicalParty/None",
    "politicalParty/Other",
    "politicalParty/Unknown",
)


@dataclass(frozen=True, slots=True)
class ModuleCatalogEntry:
    """One installable module family owned by the repo."""

    module_id: str
    domain: str
    include_entity_types: tuple[str, ...]
    include_in_geo: bool = False
    include_in_org: bool = False
    default_module_dependencies: tuple[str, ...] = ()
    include_calibrator: bool = False
    source_datasets: tuple[str, ...] = ("datacommons",)
    description: str | None = None
    # Entity IDs to package whatever their type.
    extra_entity_ids: tuple[str, ...] = ()
    # Entity IDs to drop at packaging, besides the retired and removed ones.
    exclude_entity_ids: tuple[str, ...] = ()

    @property
    def distribution(self) -> DistributionStrategy:
        """Return the distribution strategy for this module."""
        if self.module_id in REMOTE_MODULE_IDS:
            return DistributionStrategy.REMOTE
        return DistributionStrategy.BUNDLED


def module_id_to_package_name(module_id: str) -> str:
    """Convert ``"geo.countries"`` to ``"resolvekit-geo-countries"``."""
    return "resolvekit-" + module_id.replace(".", "-")


@lru_cache(maxsize=1)
def catalog_entries() -> tuple[ModuleCatalogEntry, ...]:
    """Return all concrete module catalog entries in stable order."""
    # Imported here, because the module imports the pipeline, which imports this one.
    from resolvekit.builder.groups import group_ids_in

    group_ids = group_ids_in("geo.continental_unions")
    geo_entries: list[ModuleCatalogEntry] = [
        ModuleCatalogEntry(
            module_id="geo.countries",
            domain="geo",
            include_entity_types=("geo.country",),
            include_in_geo=True,
            include_calibrator=True,
        )
    ]
    for level in range(1, GEO_MAX_ADMIN_DEPTH + 1):
        geo_entries.append(
            ModuleCatalogEntry(
                module_id=f"geo.admin{level}",
                domain="geo",
                include_entity_types=(f"geo.admin{level}",),
                include_in_geo=True,
                default_module_dependencies=(
                    ("geo.countries",) if level == 1 else (f"geo.admin{level - 1}",)
                ),
            )
        )
    geo_entries.extend(
        [
            ModuleCatalogEntry(
                module_id="geo.cities",
                domain="geo",
                include_entity_types=("geo.city",),
                include_in_geo=True,
                default_module_dependencies=(f"geo.admin{GEO_MAX_ADMIN_DEPTH}",),
            ),
            ModuleCatalogEntry(
                module_id="geo.regions",
                domain="geo",
                include_entity_types=("geo.region", "geo.subregion"),
                include_in_geo=True,
                extra_entity_ids=INTERGOVERNMENTAL_BODIES,
                # The build copies the first to org.institutions. The groups are in
                # geo.continental_unions.
                exclude_entity_ids=(*UN_STATISTICS_INSTITUTIONS, *group_ids),
            ),
            ModuleCatalogEntry(
                module_id="geo.continental_unions",
                domain="geo",
                # geo.organization (NATO, OECD, etc.) is not a DC coverage unit,
                # so it ships with the continental unions.
                include_entity_types=("geo.continental_union", "geo.organization"),
                include_in_geo=True,
                # Some groups are lists of countries, with the type geo.region.
                extra_entity_ids=group_ids,
                exclude_entity_ids=INTERGOVERNMENTAL_BODIES,
            ),
            ModuleCatalogEntry(
                module_id="geo.continents",
                domain="geo",
                # Hardcoded in builder/sources/seed/continents.py: the seven
                # continents, the Americas (Q828) and World (m49/001).
                include_entity_types=("geo.continent",),
                include_in_geo=True,
                source_datasets=("seed", "un_system"),
            ),
        ]
    )

    org_entries = [
        # Donors, lenders and other bodies that several countries or private givers
        # run. Their codes tell the roles apart (oecd:provider, wb:ids:counterpart).
        ModuleCatalogEntry(
            module_id="org.institutions",
            domain="org",
            include_entity_types=("org.institution",),
            include_in_org=True,
            source_datasets=("datacommons", "oecd_dfo", "world_bank_ids"),
        ),
        ModuleCatalogEntry(
            module_id="org.political_parties",
            domain="org",
            include_entity_types=("org.political_party",),
            include_in_org=True,
            source_datasets=("datacommons", "fec"),
        ),
        ModuleCatalogEntry(
            module_id="org.companies",
            domain="org",
            include_entity_types=("org.company", "org.corporation", "org.subsidiary"),
            include_in_org=True,
            source_datasets=("datacommons", "openfigi", "sec"),
        ),
        ModuleCatalogEntry(
            module_id="org.governments",
            domain="org",
            include_entity_types=("org.government_organization",),
            include_in_org=True,
        ),
        # Sourced from Data Commons `Source` nodes (national statistics offices,
        # research institutes, etc.). Those of an organization that has a record
        # elsewhere are in _core/linking/data/retired_ids.json.
        ModuleCatalogEntry(
            module_id="org.data_sources",
            domain="org",
            include_entity_types=("org.data_source",),
            include_in_org=True,
            exclude_entity_ids=("c/s/default",),  # "Custom Data Commons" placeholder
        ),
        # Written by the OECD enricher from its code lists. A channel often has the
        # name of a provider or an agency, so Resolver.auto() leaves this module out
        # (ON_REQUEST_MODULE_IDS in _core/api/loading/module_catalog.py).
        ModuleCatalogEntry(
            module_id="org.channels",
            domain="org",
            include_entity_types=("org.channel",),
            include_in_org=True,
            source_datasets=("oecd_dfo",),
            description="OECD CRS channels of delivery. Loads only on request.",
        ),
    ]
    return (*geo_entries, *org_entries)


@lru_cache(maxsize=1)
def _catalog_by_module_id() -> dict[str, ModuleCatalogEntry]:
    return {entry.module_id: entry for entry in catalog_entries()}


@lru_cache(maxsize=1)
def _catalog_by_entity_type() -> dict[str, str]:
    return {
        entity_type: entry.module_id
        for entry in catalog_entries()
        for entity_type in entry.include_entity_types
    }


def module_entry(module_id: str) -> ModuleCatalogEntry:
    """Return one catalog entry by module ID."""
    return _catalog_by_module_id()[module_id]


@lru_cache(maxsize=1)
def _catalog_by_entity_id() -> dict[str, str]:
    return {
        entity_id: entry.module_id
        for entry in catalog_entries()
        for entity_id in entry.extra_entity_ids
    }


def module_id_for_entity(entity_id: str, entity_type: str) -> str | None:
    """Return the ID of the module that holds an entity."""
    return _catalog_by_entity_id().get(entity_id) or _catalog_by_entity_type().get(
        entity_type.strip()
    )


@lru_cache(maxsize=1)
def geo_entries() -> tuple[ModuleCatalogEntry, ...]:
    return tuple(entry for entry in catalog_entries() if entry.include_in_geo)


@lru_cache(maxsize=1)
def org_entries() -> tuple[ModuleCatalogEntry, ...]:
    return tuple(entry for entry in catalog_entries() if entry.include_in_org)


def module_recipe(entry: ModuleCatalogEntry) -> ModuleRecipe:
    """Convert a catalog entry to a concrete build recipe."""
    return ModuleRecipe(
        module_id=entry.module_id,
        domain=entry.domain,
        entity_filter=EntityFilter(
            include_entity_types=list(entry.include_entity_types),
            extra_entity_ids=list(entry.extra_entity_ids),
            exclude_entity_ids=sorted(
                {*entry.exclude_entity_ids, *REMOVED_ENTITY_IDS, *retired_ids()}
            ),
            include_relation_targets=False,
        ),
        module_dependencies=[],
        source_datasets=list(entry.source_datasets),
        description=entry.description,
        include_calibrator=entry.include_calibrator,
    )


def build_plan_from_entries(
    entries: tuple[ModuleCatalogEntry, ...],
    *,
    options: BuildOptions | None = None,
) -> BuildPlan:
    """Return a build plan from catalog entries."""
    return BuildPlan(
        recipes=[module_recipe(entry) for entry in entries],
        options=options or BuildOptions(),
    )
