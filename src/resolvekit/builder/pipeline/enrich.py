"""Enrichment stage: inject curated entity-graph data after reconcile.

Enrichments shape the staging entity graph so packaged datapacks contain
the right rows for resolution. Each enricher targets one entity type and
is idempotent: re-running a build yields zero net changes the second time
because inserts collide on the ``names`` PK and deletes target rows that
have already been removed.

Two flavors of enricher are supported:

* **Adders** return rows to insert, such as formal designations, CLDR
  multilingual aliases and ``St.`` abbreviations.
* **Filters** return ``entity_ids_to_delete`` for entities that corrupt
  resolution (UN aggregate placeholders, ``[former]`` historical states).

Enrichers run on the staging DB (the shared geo store for geo, the run-local DB
otherwise), so their rows pass through validate, package and QA.

To register an enricher for a new entity type, append it to ``_ENRICHERS``
under the matching entity-type key.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from resolvekit._core.linking.containment import COUNTRY_RELATION
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit.builder.containment import build_containment_contribution
from resolvekit.builder.country_geonames_aliases import (
    build_geonames_country_aliases_contribution,
)
from resolvekit.builder.country_links import country_links
from resolvekit.builder.entity_validity import build_entity_validity_contribution
from resolvekit.builder.formal_names import (
    COUNTRY_ENTITY_TYPE,
    build_formal_name_contribution,
    build_removed_name_contribution,
    build_short_name_contribution,
)
from resolvekit.builder.groups import (
    build_group_contribution,
    build_type_contribution,
)
from resolvekit.builder.institutions import build_institution_contributions
from resolvekit.builder.oecd_curation import (
    build_oecd_curation_contribution,
    rows_for,
)
from resolvekit.builder.oecd_dac import build_oecd_contributions
from resolvekit.builder.pipeline.contribution import (
    GraphContribution,
    apply_contribution,
    name_row,
    relation_row,
)
from resolvekit.builder.pipeline.geo_staging import canonical_staging_db
from resolvekit.builder.source_files import (
    EntityId,
    Names,
    SourceModel,
    read_source,
)
from resolvekit.builder.sqlite import rebuild_fts
from resolvekit.builder.sqlite.context import connect_sqlite, transaction
from resolvekit.builder.sqlite.repair import repair_names
from resolvekit.builder.un_geography import build_un_geography_contribution

if TYPE_CHECKING:
    from resolvekit.builder.pipeline.core import BuildContext

logger = logging.getLogger(__name__)

REGION_ENTITY_TYPE = "geo.region"

EnricherFn = Callable[[Path], GraphContribution]

# Per-table deltas reported for a domain whose staging DB is absent.
_ZERO_DELTAS: dict[str, int] = {
    "entities": 0,
    "names": 0,
    "codes": 0,
    "relations": 0,
}


# Former countries that Data Commons has no record of. Their codes are below, their other
# names in formal_names.yaml, their dates in entity_validity.yaml and their regions in
# containment.py.
ADDED_COUNTRIES: dict[str, str] = {
    "country/SCG": "Serbia and Montenegro",
    "country/SUN": "Soviet Union",
    "country/YMD": "South Yemen",
}

# Codes that Data Commons lacks or has wrong. Each replaces the code of the same system.
COUNTRY_CODES: dict[str, dict[str, str]] = {
    "country/ALA": {"iso2": "AX", "iso3": "ALA", "iso_numeric": "248"},
    "country/BES": {"iso2": "BQ"},
    "country/CUW": {"iso2": "CW"},
    "country/SSD": {"iso2": "SS"},
    # Assigned by users, as XKX is. GeoNames, CLDR and Wikidata (Q1246) have it.
    # https://download.geonames.org/export/dump/countryInfo.txt
    "country/XKS": {"iso2": "XK"},
    # Former codes, recorded in ISO 3166-3.
    "country/CSK": {"iso3": "CSK"},
    "country/DDR": {"iso3": "DDR"},
    "country/SCG": {"iso3": "SCG", "iso_numeric": "891", "wikidata": "Q37024"},
    "country/SUN": {
        "iso3": "SUN",
        "iso_numeric": "810",
        "undata": "undata-geo:G00003240",
        "wikidata": "Q15180",
    },
    "country/YMD": {
        "iso3": "YMD",
        "iso_numeric": "720",
        "undata": "undata-geo:G00000800",
        "wikidata": "Q199841",
    },
    "country/YUG": {"iso3": "YUG"},
    # Codes in use at the Games. Data Commons has the former codes ROC for Taiwan and
    # LIB for Lebanon, and none for Puerto Rico.
    # https://www.olympics.com/ioc/national-olympic-committees
    "country/LBN": {"ioccountrycode": "LBN"},
    # FIPS 10-4 code: https://download.geonames.org/export/dump/countryInfo.txt
    "country/PRI": {"fips104": "RQ", "ioccountrycode": "PUR"},
    "country/TWN": {"ioccountrycode": "TPE"},
}


def build_added_country_contribution(db_path: Path) -> GraphContribution:
    """Add a record for each of ``ADDED_COUNTRIES`` to a database of countries."""
    normalizer = TextNormalizer()
    contribution = GraphContribution()
    for entity_id, name in ADDED_COUNTRIES.items():
        norm = normalizer.normalize(name)
        contribution.entities.append(
            {
                "entity_id": entity_id,
                "entity_type": COUNTRY_ENTITY_TYPE,
                "canonical_name": name,
                "canonical_name_norm": norm,
            }
        )
        contribution.names.append(
            name_row(
                entity_id, name, value_norm=norm, name_kind="canonical", is_preferred=1
            )
        )
        contribution.codes.append(
            {
                "entity_id": entity_id,
                "system": "dcid",
                "value": entity_id,
                "value_norm": entity_id.casefold(),
            }
        )
    return contribution


def build_country_code_contribution(db_path: Path) -> GraphContribution:
    """Set ``COUNTRY_CODES`` before the CLDR, group and containment lookups."""
    with connect_sqlite(db_path) as conn:
        countries = {
            row[0]
            for row in conn.execute(
                "SELECT entity_id FROM entities WHERE entity_type = ?",
                (COUNTRY_ENTITY_TYPE,),
            )
        }
    return GraphContribution(
        corrected_codes=[
            {
                "entity_id": entity_id,
                "system": system,
                "value": value,
                "value_norm": value.casefold(),
            }
            for entity_id, codes in COUNTRY_CODES.items()
            if entity_id in countries
            for system, value in codes.items()
        ]
    )


def build_m49_code_contribution(db_path: Path) -> GraphContribution:
    """Give each country with an ISO numeric code the same code in ``m49``.

    ISO 3166-1 takes its numeric codes from the UN's M.49 list. Runs after
    ``build_country_code_contribution``, which corrects the ISO codes.
    """
    with connect_sqlite(db_path) as conn:
        rows = conn.execute(
            "SELECT entity_id, value FROM codes JOIN entities USING (entity_id) "
            "WHERE system = 'iso_numeric' AND entity_type = ?",
            (COUNTRY_ENTITY_TYPE,),
        ).fetchall()
    return GraphContribution(
        corrected_codes=[
            {
                "entity_id": entity_id,
                "system": "m49",
                "value": value.zfill(3),
                "value_norm": value.zfill(3),
            }
            for entity_id, value in rows
        ]
    )


def build_multilingual_names_contribution(db_path: Path) -> GraphContribution:
    """Add multilingual country names from CLDR (en/es/fr/ru/zh/ar + extras).

    One name of each language is marked as preferred, for ``to="name:<lang>"``.

    Source rows come from
    :func:`resolvekit.calibration.adapters.multilingual_names.generate_name_rows`,
    which reads the pooch-cached CLDR zip.
    """
    # Import the leaf module. The adapters package imports NumPy and pandas via
    # synthetic.py, which a geo build with only the `data` extra lacks.
    from resolvekit._core.store import SQLiteEntityStore
    from resolvekit.calibration.adapters.multilingual_names import (
        generate_name_rows,
    )

    store = SQLiteEntityStore(db_path)
    try:
        rows = generate_name_rows(store=store)
    finally:
        store.close()

    return GraphContribution(names=rows)


def _build_st_aliases_contribution(db_path: Path) -> GraphContribution:
    """For every ``Saint X`` country alias, also emit ``St. X`` and ``St X``.

    CLDR adds many ``St.`` short forms, but not for every long alias, such as
    ``Saint Vincent and the Grenadines``. Variants are derived from the English
    ``Saint X`` rows.

    Must run after the multilingual enricher has committed, to see its rows.
    """
    normalizer = TextNormalizer()

    with connect_sqlite(db_path) as conn:
        rows = conn.execute(
            """
            SELECT entity_id, value
            FROM names
            WHERE entity_id IN (
                SELECT entity_id FROM entities WHERE entity_type = ?
            )
            AND lang = 'en'
            AND value LIKE 'Saint %'
            """,
            (COUNTRY_ENTITY_TYPE,),
        ).fetchall()

    name_dicts: list[dict] = []
    for entity_id, value in rows:
        suffix = str(value)[len("Saint ") :]
        if not suffix:
            continue
        for variant in (f"St. {suffix}", f"St {suffix}"):
            name_dicts.append(
                {
                    "entity_id": str(entity_id),
                    "name_kind": "alias",
                    "value": variant,
                    "value_norm": normalizer.normalize(variant),
                    "lang": "en",
                    "script": "",
                    "is_preferred": 0,
                }
            )

    return GraphContribution(names=name_dicts)


_REGION_ALIASES_YAML_PATH = (
    Path(__file__).parent.parent / "data" / "region_aliases.yaml"
)


class _RegionAliases(SourceModel):
    entity_id: EntityId
    aliases: Names


class _RegionAliasesFile(SourceModel):
    version: int
    aliases: tuple[_RegionAliases, ...]


def _build_region_aliases_contribution(db_path: Path) -> GraphContribution:
    """Add curated short-form aliases for geo.region entities (pure read).

    Reads ``builder/data/region_aliases.yaml``. It covers undata-geo regions
    whose canonical names carry an "MDG Region:" prefix or an income-level suffix,
    so that the plain label (e.g. "Sub-Saharan Africa") would not match.

    Only emits rows for entity_ids present in ``db_path``, so partial staging DBs
    are safe.
    """
    entries = read_source(_REGION_ALIASES_YAML_PATH, _RegionAliasesFile).aliases

    with connect_sqlite(db_path) as conn:
        present_ids = {
            str(row[0])
            for row in conn.execute(
                "SELECT entity_id FROM entities WHERE entity_type = ?",
                (REGION_ENTITY_TYPE,),
            ).fetchall()
        }

    if not present_ids:
        return GraphContribution()

    normalizer = TextNormalizer()
    name_dicts: list[dict] = []
    for entry in entries:
        entity_id = entry.entity_id
        if entity_id not in present_ids:
            continue
        for alias in entry.aliases:
            name_dicts.append(
                {
                    "entity_id": entity_id,
                    "name_kind": "alias",
                    "value": alias,
                    "value_norm": normalizer.normalize(alias),
                    "lang": "en",
                    "script": "",
                    "is_preferred": 0,
                }
            )

    return GraphContribution(names=name_dicts)


# UN statistics aggregates and placeholders among ``geo.region`` entities. They
# win exact-name matches over countries (``Federal Republic of Germany`` gives
# ``undata-geo/G00001020``, not ``country/DEU``) and match queries that should
# not match (``not applicable`` gives ``undata-geo/G00900010``).
_REGION_NOISE_ID_PATTERNS: tuple[str, ...] = (
    "undata-geo/G009%",  # admin placeholders ("Not applicable", "Bunkers", ...)
)
_REGION_NOISE_NAME_PATTERNS: tuple[str, ...] = (
    "%[former]%",
    "%: All cities or breakdown%",
    "%not elsewhere specified%",
)

# Deleted whatever their entity type. G00003070 ("Taiwan province of China")
# holds the exact UN long name and so beats country/TWN.
_REGION_NOISE_EXPLICIT_IDS: tuple[str, ...] = ("undata-geo/G00003070",)


def _build_region_filter_contribution(db_path: Path) -> GraphContribution:
    """Identify UN-aggregate placeholder ``geo.region`` entities for removal.

    Returns a ``GraphContribution`` with ``entity_ids_to_delete`` populated.
    ``apply_contribution`` cascades the deletes across names/codes/relations/entities.
    """
    id_clauses = [
        f"entity_id LIKE '{pattern}'" for pattern in _REGION_NOISE_ID_PATTERNS
    ]
    name_clauses = [
        f"canonical_name LIKE '{pattern}'" for pattern in _REGION_NOISE_NAME_PATTERNS
    ]
    where = " OR ".join(id_clauses + name_clauses)
    pattern_sql = f"SELECT entity_id FROM entities WHERE entity_type = ? AND ({where})"

    placeholders = ", ".join("?" * len(_REGION_NOISE_EXPLICIT_IDS))
    explicit_sql = f"SELECT entity_id FROM entities WHERE entity_id IN ({placeholders})"

    union_sql = f"{pattern_sql} UNION {explicit_sql}"

    with connect_sqlite(db_path) as conn:
        params: tuple = (REGION_ENTITY_TYPE, *_REGION_NOISE_EXPLICIT_IDS)
        ids = [str(row[0]) for row in conn.execute(union_sql, params)]

    if not ids:
        return GraphContribution()

    return GraphContribution(entity_ids_to_delete=ids)


def _build_country_link_contribution(db_path: Path) -> GraphContribution:
    """Link each city and administrative area to its country."""
    with connect_sqlite(db_path) as conn:
        types = dict(conn.execute("SELECT entity_id, entity_type FROM entities"))
        parents: dict[str, list[str]] = {}
        for place, parent in conn.execute(
            "SELECT entity_id, target_id FROM relations"
            " WHERE relation_type = 'contained_in'"
        ):
            parents.setdefault(place, []).append(parent)
    links = country_links(
        [
            place
            for place, kind in types.items()
            if kind == "geo.city" or kind.startswith("geo.admin")
        ],
        parents=parents,
        countries={
            place for place, kind in types.items() if kind == COUNTRY_ENTITY_TYPE
        },
    )
    return GraphContribution(
        relations=[
            relation_row(place, COUNTRY_RELATION, country) for place, country in links
        ]
    )


# Enrichers by the entity_type they target. An enricher runs only if that type is
# in the database, and enrichers under one key run in list order.
#
# Each takes ``db_path``, must be idempotent and returns a ``GraphContribution``.
# Each is committed before the next reads, which st_aliases needs to see the
# multilingual rows. ``stage_enrich`` rebuilds FTS once, after this loop and the
# OECD pass (see tests/builder/test_enrich_fts_ordering.py).
#
# Prominence is not registered here. It needs about 600K Data Commons calls and a
# complete shared store, so scripts/build/enrich_prominence.py runs it separately.
_ENRICHERS: dict[str, list[EnricherFn]] = {
    COUNTRY_ENTITY_TYPE: [
        build_added_country_contribution,
        build_country_code_contribution,
        build_m49_code_contribution,
        build_un_geography_contribution,
        build_entity_validity_contribution,
        build_formal_name_contribution,
        build_short_name_contribution,
        build_multilingual_names_contribution,
        _build_st_aliases_contribution,
        build_group_contribution,
        build_containment_contribution,
        build_geonames_country_aliases_contribution,
        _build_country_link_contribution,
        build_removed_name_contribution,
    ],
    REGION_ENTITY_TYPE: [
        _build_region_aliases_contribution,
        _build_region_filter_contribution,
    ],
}


def stage_enrich(context: BuildContext) -> None:
    """Apply registered enrichers to the canonical staging databases.

    Geo uses the shared geo store and other domains the run-local staging DB.
    Per-table deltas per enricher are recorded under ``staging_enrich``.

    Domains come from the plan's recipes, not the discovered chunks, so
    enrichment still runs when shared coverage made discover a no-op.
    """
    report: dict[str, dict[str, Any]] = {}

    # Rebuild after the OECD pass too, or its names would miss the index.
    dbs_needing_fts: set[Path] = set()

    domains_in_plan = sorted({recipe.domain for recipe in context.plan.recipes})
    for domain in domains_in_plan:
        db_path = canonical_staging_db(context, domain)
        if db_path is None:
            continue

        domain_report = _enrich_database(db_path)
        if domain_report["names_changed"]:
            dbs_needing_fts.add(db_path)
        report[domain] = domain_report

    databases = {
        domain: db
        for domain in ("geo", "org")
        if (db := canonical_staging_db(context, domain)) is not None
    }
    if databases:
        organization_report, renamed = enrich_organizations(databases)
        report.update(organization_report)
        dbs_needing_fts |= renamed

    for db_path in dbs_needing_fts:
        if db_path.exists():
            rebuild_fts(db_path)

    context.state.set_meta("staging_enrich", report)


# Codes of the Federal Election Commission for the parties of Puerto Rico.
_PUERTO_RICAN = frozenset({"NPP", "PPD", "PRI"})


def build_party_contributions(
    databases: Mapping[str, Path],
) -> dict[str, GraphContribution]:
    """Give each political party its country (pure read).

    All of them are from the list of the Federal Election Commission of the United
    States, which has the code of each and covers Puerto Rico.
    """
    contributions = {domain: GraphContribution() for domain in databases}
    if "org" in databases:
        with connect_sqlite(databases["org"]) as conn:
            parties = conn.execute(
                "SELECT entity_id, value FROM codes WHERE system = 'fec:party'"
            ).fetchall()
        contributions["org"].entity_attrs = [
            {
                "entity_id": party,
                "attrs": {"country_code": "PR" if code in _PUERTO_RICAN else "US"},
            }
            for party, code in parties
        ]
    return contributions


def enrich_organizations(
    databases: Mapping[str, Path],
) -> tuple[dict[str, dict[str, Any]], set[Path]]:
    """Add the OECD lists, and give each organization one record, its type and names.

    Args:
        databases: The staging databases of the ``geo`` and ``org`` domains that the
            build has.

    Returns:
        The per-table deltas of each step, and the databases whose names changed.
    """

    def curate() -> dict[str, GraphContribution]:
        curation = build_oecd_curation_contribution(list(databases.values()))
        return {domain: rows_for(curation, db) for domain, db in databases.items()}

    # Each step reads what the one before it wrote.
    steps: dict[str, Callable[[], dict[str, GraphContribution]]] = {
        "oecd_dac": lambda: build_oecd_contributions(
            geo_db=databases.get("geo"), org_db=databases.get("org")
        ),
        "oecd_curation": curate,
        "institutions": lambda: build_institution_contributions(databases),
        "types": lambda: {"geo": build_type_contribution(), "org": GraphContribution()},
        "parties": lambda: build_party_contributions(databases),
    }
    report: dict[str, dict[str, Any]] = {}
    renamed: set[Path] = set()
    for step, build in steps.items():
        contributions = build()
        deltas = {domain: _ZERO_DELTAS.copy() for domain in ("geo", "org")}
        for domain, db in databases.items():
            with connect_sqlite(db, busy_timeout_ms=30000) as conn, transaction(conn):
                deltas[domain] = apply_contribution(
                    conn=conn, contribution=contributions[domain]
                )
            if deltas[domain]["names"] or contributions[domain].canonical_names:
                renamed.add(db)
        report[step] = {"deltas": deltas}
    renamed |= {db for db in databases.values() if repair_names(db)}
    return report, renamed


def _enrich_database(db_path: Path) -> dict[str, Any]:
    """Run every applicable enricher against one database.

    Each contribution is committed before the next enricher reads.

    ``names_changed`` sums absolute names-row deltas and the replaced canonical names,
    so that deletions and replacements also trigger an FTS rebuild.
    """
    present_types = _entity_types_present(db_path)

    results: dict[str, dict[str, dict[str, int]]] = {}
    names_changed = 0
    for entity_type, enrichers in _ENRICHERS.items():
        if entity_type not in present_types:
            continue
        per_enricher: dict[str, dict[str, int]] = {}
        for enricher in enrichers:
            contribution = enricher(db_path)
            with (
                connect_sqlite(db_path, busy_timeout_ms=30000) as conn,
                transaction(conn),
            ):
                deltas = apply_contribution(conn=conn, contribution=contribution)
            per_enricher[getattr(enricher, "__name__", repr(enricher))] = deltas
            # A new canonical name can leave the number of rows as it was.
            names_changed += abs(deltas["names"]) + len(contribution.canonical_names)
        results[entity_type] = per_enricher

    return {
        "results": results,
        "names_changed": names_changed,
    }


def _entity_types_present(db_path: Path) -> set[str]:
    """Return the distinct entity types found in a staging database."""
    with connect_sqlite(db_path) as conn:
        rows = conn.execute("SELECT DISTINCT entity_type FROM entities").fetchall()
    return {str(row[0]) for row in rows if row[0] is not None}
