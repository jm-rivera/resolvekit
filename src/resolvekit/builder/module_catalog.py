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
                # The build copies these to org.institutions.
                exclude_entity_ids=UN_STATISTICS_INSTITUTIONS,
            ),
            ModuleCatalogEntry(
                module_id="geo.continental_unions",
                domain="geo",
                # geo.organization (NATO, OECD, etc.) is not a DC coverage unit,
                # so it ships with the continental unions.
                include_entity_types=("geo.continental_union", "geo.organization"),
                include_in_geo=True,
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


def module_id_for_entity_type(entity_type: str) -> str | None:
    """Return the owning module ID for a canonical entity type."""
    return _catalog_by_entity_type().get(entity_type.strip())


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
