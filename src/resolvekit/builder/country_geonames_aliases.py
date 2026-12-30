"""GeoNames alternateNames enricher for geo.country entities.

Injects country name aliases from the GeoNames alternateNames dump
(https://download.geonames.org/export/dump/alternateNames.zip,
Creative Commons Attribution 4.0 International License) into the
staging entity graph.

GeoNames alternate names cover four categories:
- Canonical preferred names per language (``isPreferredName=1``)
- Short-form names (``isShortName=1``)
- Historical names (``isHistoric=1``), such as former state and colonial names
- Colloquial names (``isColloquial=1``)

Only en, de, es and fr are read. The main targets are historical and colloquial
names that Data Commons lacks. INSERT OR IGNORE drops names that CLDR already
added.

The ``countryInfo.txt`` file maps GeoNames country IDs to ISO 3166-1
alpha-2 codes, which resolve against the entity store's ``iso2`` code
system. Only rows whose GeoNames ID appears in ``countryInfo.txt`` are
processed (approximately 252 country-level entries).
"""

from __future__ import annotations

import csv
import logging
import zipfile
from io import TextIOWrapper
from pathlib import Path

from resolvekit._core.util.normalization import TextNormalizer
from resolvekit.builder.pipeline.contribution import GraphContribution
from resolvekit.builder.sqlite.context import connect_sqlite
from resolvekit.calibration.adapters.geonames import (
    COUNTRY_INFO_URL,
    GEONAMES_URL,
    download_geonames,
    read_country_info,
)

logger = logging.getLogger(__name__)

COUNTRY_ENTITY_TYPE = "geo.country"

# Keep consistent with the CLDR and multilingual_names enrichers.
_TARGET_LANGUAGES: frozenset[str] = frozenset({"en", "de", "fr", "es"})

# GeoNames isolanguage codes to skip (non-name identifiers).
_SKIP_ISOLANGUAGES: frozenset[str] = frozenset(
    {"link", "post", "iata", "icao", "faac", "wkdt", "unlc", "abbr", "fr_1793"}
)

# Script annotations for non-Latin languages (matches multilingual_names convention).
_LANG_SCRIPT: dict[str, str] = {
    "ru": "Cyrl",
    "zh": "Hans",
    "ar": "Arab",
    "ja": "Jpan",
}


def _build_iso2_to_entity(db_path: Path) -> dict[str, str]:
    """Read the iso2 code to entity_id mapping from the staging database."""
    with connect_sqlite(db_path) as conn:
        rows = conn.execute(
            "SELECT c.entity_id, c.value FROM codes c"
            " INNER JOIN entities e ON e.entity_id = c.entity_id"
            " WHERE c.system = 'iso2' AND e.entity_type = ?",
            (COUNTRY_ENTITY_TYPE,),
        ).fetchall()
    return {str(row[1]).lower(): str(row[0]) for row in rows}


def _current_names(db_path: Path) -> dict[tuple[str, str], set[str]]:
    """Return the normalized names in the staging DB, by (entity_id, lang)."""
    from collections import defaultdict

    names: dict[tuple[str, str], set[str]] = defaultdict(set)
    with connect_sqlite(db_path) as conn:
        for row in conn.execute(
            "SELECT entity_id, lang, value_norm FROM names"
            " WHERE entity_id IN (SELECT entity_id FROM entities WHERE entity_type = ?)",
            (COUNTRY_ENTITY_TYPE,),
        ):
            names[(str(row[0]), str(row[1]))].add(str(row[2]))
        for row in conn.execute(
            "SELECT entity_id, canonical_name_norm FROM entities WHERE entity_type = ?",
            (COUNTRY_ENTITY_TYPE,),
        ):
            names[(str(row[0]), "en")].add(str(row[1]))
    return names


def build_geonames_country_aliases_contribution(
    db_path: Path,
    *,
    cache_dir: Path | None = None,
) -> GraphContribution:
    """Compute GeoNames alternate-name alias rows for geo.country entities.

    Downloads (or reuses the pooch cache for) GeoNames alternateNames.zip
    and countryInfo.txt, filters to country-level entries in the target
    languages, and returns a ``GraphContribution`` with the new name rows.

    The caller (pipeline) writes them via ``apply_contribution`` with
    INSERT OR IGNORE, so the operation is idempotent and safe to re-run.

    Args:
        db_path: Path to the staging SQLite database.
        cache_dir: Directory for pooch caches; defaults to the pooch user
            cache when ``None``.
    """
    iso2_to_entity = _build_iso2_to_entity(db_path)
    if not iso2_to_entity:
        logger.debug("GeoNames country aliases: no country entities in staging DB")
        return GraphContribution()

    geoname_to_iso2 = read_country_info(download_geonames(COUNTRY_INFO_URL, cache_dir))
    current = _current_names(db_path)
    normalizer = TextNormalizer()

    zip_path = download_geonames(GEONAMES_URL, cache_dir)

    name_dicts: list[dict] = []
    seen: set[tuple[str, str, str]] = set()  # (entity_id, value_norm, lang)

    with (
        zipfile.ZipFile(zip_path) as zf,
        zf.open("alternateNames.txt") as raw,
    ):
        text_stream = TextIOWrapper(raw, encoding="utf-8", errors="replace")
        reader = csv.reader(text_stream, delimiter="\t")
        for row in reader:
            if len(row) < 4:
                continue

            isolanguage = row[2].strip()
            if not isolanguage:
                continue
            if isolanguage in _SKIP_ISOLANGUAGES:
                continue
            if isolanguage not in _TARGET_LANGUAGES:
                continue

            geoname_id = row[1].strip()
            if geoname_id not in geoname_to_iso2:
                continue

            alt_name = row[3].strip()
            if not alt_name or len(alt_name) < 2:
                continue

            entity_id = iso2_to_entity.get(geoname_to_iso2[geoname_id])
            if not entity_id:
                continue

            value_norm = normalizer.normalize(alt_name)
            if not value_norm:
                continue

            key = (entity_id, value_norm, isolanguage)
            if key in seen:
                continue

            # Skip if already in the staging DB
            existing = current.get((entity_id, isolanguage), set())
            if value_norm in existing:
                continue

            seen.add(key)
            script = _LANG_SCRIPT.get(isolanguage, "")
            name_dicts.append(
                {
                    "entity_id": entity_id,
                    "name_kind": "alias",
                    "value": alt_name,
                    "value_norm": value_norm,
                    "lang": isolanguage,
                    "script": script,
                    "is_preferred": 0,
                }
            )

    logger.info("GeoNames country aliases: prepared %d new name rows", len(name_dicts))
    return GraphContribution(names=name_dicts)
