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
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from resolvekit.builder.containment import build_containment_contribution
from resolvekit.builder.country_geonames_aliases import (
    build_geonames_country_aliases_contribution,
)
from resolvekit.builder.entity_validity import build_entity_validity_contribution
from resolvekit.builder.formal_names import (
    COUNTRY_ENTITY_TYPE,
    build_formal_name_contribution,
)
from resolvekit.builder.groups import build_group_contribution
from resolvekit.builder.oecd_curation import (
    build_oecd_curation_contribution,
    rows_for,
)
from resolvekit.builder.oecd_dac import build_oecd_contributions
from resolvekit.builder.pipeline.contribution import (
    GraphContribution,
    apply_contribution,
)
from resolvekit.builder.pipeline.geo_staging import canonical_staging_db
from resolvekit.builder.sqlite import rebuild_fts
from resolvekit.builder.sqlite.context import connect_sqlite, transaction
from resolvekit.builder.un_geography import build_un_geography_contribution
from resolvekit.core.util.normalization import TextNormalizer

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


def _country_code_supplements(db_path: Path) -> GraphContribution:
    """Fill ISO gaps before CLDR, group and containment lookups.

    Data Commons omits some current ISO 3166-1 codes and the former
    alpha-3 codes recorded in ISO 3166-3. Never overwrite upstream codes.
    """
    codes = {
        "country/ALA": {"iso2": "AX", "iso3": "ALA", "iso_numeric": "248"},
        "country/BES": {"iso2": "BQ"},
        "country/CUW": {"iso2": "CW"},
        "country/SSD": {"iso2": "SS"},
        "country/CSK": {"iso3": "CSK"},
        "country/DDR": {"iso3": "DDR"},
        "country/YUG": {"iso3": "YUG"},
    }
    with connect_sqlite(db_path) as conn:
        countries = {
            row[0]
            for row in conn.execute(
                "SELECT entity_id FROM entities WHERE entity_type = ?",
                (COUNTRY_ENTITY_TYPE,),
            )
        }
    return GraphContribution(
        codes=[
            {
                "entity_id": eid,
                "system": system,
                "value": value,
                "value_norm": value.casefold(),
            }
            for eid, systems in codes.items()
            if eid in countries
            for system, value in systems.items()
        ]
    )


def _build_multilingual_names_contribution(db_path: Path) -> GraphContribution:
    """Add multilingual country names from CLDR (en/es/fr/ru/zh/ar + extras).

    Source rows come from
    :func:`resolvekit.calibration.adapters.multilingual_names.generate_name_rows`,
    which reads the pooch-cached CLDR zip, with Babel as fallback.
    """
    # Import the leaf module. The adapters package imports NumPy and pandas via
    # synthetic.py, which a geo build with only the `data` extra lacks.
    from resolvekit.calibration.adapters.multilingual_names import (
        generate_name_rows,
    )
    from resolvekit.core.store import SQLiteEntityStore

    store = SQLiteEntityStore(db_path)
    try:
        rows = generate_name_rows(store=store)
    finally:
        store.close()

    if not rows:
        return GraphContribution()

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


def _build_region_aliases_contribution(db_path: Path) -> GraphContribution:
    """Add curated short-form aliases for geo.region entities (pure read).

    Reads ``builder/data/region_aliases.yaml``. It covers undata-geo regions
    whose canonical names carry an "MDG Region:" prefix or an income-level suffix,
    so that the plain label (e.g. "Sub-Saharan Africa") would not match.

    Only emits rows for entity_ids present in ``db_path``, so partial staging DBs
    are safe.
    """
    try:
        import yaml as _yaml
    except ImportError as e:
        raise ImportError(
            "region_aliases enricher requires pyyaml. "
            "Install with: pip install 'resolvekit[data]'"
        ) from e

    with _REGION_ALIASES_YAML_PATH.open("r", encoding="utf-8") as fh:
        data = _yaml.safe_load(fh) or {}

    entries = data.get("aliases", [])
    if not entries:
        return GraphContribution()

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
        entity_id = str(entry["entity_id"])
        if entity_id not in present_ids:
            continue
        for alias in entry.get("aliases", []):
            alias_str = str(alias)
            name_dicts.append(
                {
                    "entity_id": entity_id,
                    "name_kind": "alias",
                    "value": alias_str,
                    "value_norm": normalizer.normalize(alias_str),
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
        _country_code_supplements,
        build_un_geography_contribution,
        build_entity_validity_contribution,
        build_formal_name_contribution,
        _build_multilingual_names_contribution,
        _build_st_aliases_contribution,
        build_group_contribution,
        build_containment_contribution,
        build_geonames_country_aliases_contribution,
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
        db_path = canonical_staging_db(context, domain, phase="enrich")
        if db_path is None:
            continue

        domain_report = _enrich_database(db_path)
        if domain_report["names_changed"]:
            dbs_needing_fts.add(db_path)
        report[domain] = domain_report

    geo_db = canonical_staging_db(context, "geo", phase="enrich")
    org_db = canonical_staging_db(context, "org", phase="enrich")
    if geo_db is not None or org_db is not None:
        contribs = build_oecd_contributions(geo_db=geo_db, org_db=org_db)
        oecd_deltas: dict[str, dict[str, int]] = {}
        for domain_key, db in (("geo", geo_db), ("org", org_db)):
            if db is None:
                oecd_deltas[domain_key] = _ZERO_DELTAS.copy()
                continue
            with connect_sqlite(db, busy_timeout_ms=30000) as conn, transaction(conn):
                deltas = apply_contribution(
                    conn=conn, contribution=contribs[domain_key]
                )
            oecd_deltas[domain_key] = deltas
            if deltas["names"] != 0:
                dbs_needing_fts.add(db)
        report.setdefault("oecd_dac", {})["deltas"] = oecd_deltas

        # Reads the entities that the OECD pass has just written.
        databases = {"geo": geo_db, "org": org_db}
        curation = build_oecd_curation_contribution(
            [db for db in databases.values() if db is not None]
        )
        curation_deltas = {}
        for domain_key, db in databases.items():
            if db is None:
                curation_deltas[domain_key] = _ZERO_DELTAS.copy()
                continue
            rows = rows_for(curation, db)
            with connect_sqlite(db, busy_timeout_ms=30000) as conn, transaction(conn):
                deltas = apply_contribution(conn=conn, contribution=rows)
            curation_deltas[domain_key] = deltas
            if deltas["names"] != 0:
                dbs_needing_fts.add(db)
        report["oecd_curation"] = {"deltas": curation_deltas}

    for db_path in dbs_needing_fts:
        if db_path.exists():
            rebuild_fts(db_path)

    context.state.set_meta("staging_enrich", report)


def _enrich_database(db_path: Path) -> dict[str, Any]:
    """Run every applicable enricher against one database.

    Each contribution is committed before the next enricher reads.

    ``names_changed`` sums absolute names-row deltas, so that deletions also
    trigger an FTS rebuild.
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
            names_changed += abs(deltas["names"])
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
