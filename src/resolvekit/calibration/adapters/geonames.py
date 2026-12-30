"""GeoNames alternateNames adapter."""

from __future__ import annotations

import csv
import functools
import hashlib
import logging
import zipfile
from io import TextIOWrapper
from pathlib import Path
from typing import TYPE_CHECKING

from resolvekit.calibration.dataset import LabeledExample

if TYPE_CHECKING:
    from resolvekit._core.store import EntityStore

logger = logging.getLogger(__name__)

GEONAMES_URL = "https://download.geonames.org/export/dump/alternateNames.zip"
COUNTRY_INFO_URL = "https://download.geonames.org/export/dump/countryInfo.txt"

# Non-name isolanguage codes to skip
_SKIP_ISOLANGUAGES = frozenset(["link", "post", "iata", "icao", "faac", "wkdt", "unlc"])


def download_geonames(url: str, cache_dir: Path | None) -> Path:
    """Download one of the two GeoNames files, or reuse the cached copy.

    GeoNames replaces both files at the same URL, so no hash is pinned.
    """
    import pooch

    path = Path(pooch.retrieve(url=url, known_hash=None, path=cache_dir))
    _log_sha256(path)
    return path


@functools.cache
def _log_sha256(path: Path) -> None:
    """Log the SHA-256 of *path*, once per process."""
    with path.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    logger.info("GeoNames file %s has SHA-256 %s", path, digest)


def _parse_row(
    row: list[str],
    store: EntityStore,
    geonameid_to_iso2: dict[str, str],
    languages: frozenset[str] | None,
) -> LabeledExample | None:

    # Expected columns: alternateNameId, geonameId, isolanguage,
    # alternateName, isPreferredName, isShortName, isColloquial,
    # isHistoric, from, to
    if len(row) < 4:
        return None

    isolanguage = row[2].strip()
    if isolanguage in _SKIP_ISOLANGUAGES:
        return None
    if languages is not None and isolanguage not in languages:
        return None

    geoname_id = row[1].strip()
    alternate_name = row[3].strip()
    if not alternate_name or not geoname_id:
        return None

    # Try direct geonames code lookup first (works when the store
    # has geonames codes, e.g. city/region datapacks).
    entity_ids = store.lookup_code("geonames", geoname_id)

    # Fall back to ISO2 bridge via countryInfo.txt mapping.
    if not entity_ids:
        iso2 = geonameid_to_iso2.get(geoname_id)
        if iso2:
            entity_ids = store.lookup_code("iso2", iso2)

    if not entity_ids:
        return None

    return LabeledExample(
        query_text=alternate_name,
        expected_entity_id=entity_ids[0],
        source_adapter="geonames",
        domain="geo",
    )


def read_country_info(path: Path) -> dict[str, str]:
    """Read the geonameId to iso2 mapping from countryInfo.txt.

    Raises:
        ValueError: If the file holds no country.
    """
    mapping: dict[str, str] = {}
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            cols = line.split("\t")
            if len(cols) > 16:
                iso2 = cols[0].strip().lower()
                geoname_id = cols[16].strip()
                if iso2 and geoname_id:
                    mapping[geoname_id] = iso2

    if not mapping:
        raise ValueError(f"No countries found in the GeoNames file {path}")
    return mapping


def geonames_generate_geo_pairs(
    *,
    store: EntityStore,
    languages: list[str] | None = None,
    cache_dir: str | Path | None = None,
    limit: int | None = None,
) -> list[LabeledExample]:
    """Generate (alternate name, DCID) pairs from GeoNames.

    Args:
        store: Entity store providing ``lookup_code('iso2', code)``.
        languages: Language codes to include. Defaults to
            :data:`~resolvekit.calibration.adapters._cldr_source.DEFAULT_LANGUAGES`.
        cache_dir: Pooch cache for GeoNames file downloads.
        limit: Maximum number of examples to return.
    """
    from resolvekit.calibration.adapters._cldr_source import DEFAULT_LANGUAGES

    selected_langs: frozenset[str] | None = (
        frozenset(languages) if languages is not None else frozenset(DEFAULT_LANGUAGES)
    )
    cache_path = Path(cache_dir) if cache_dir else None

    zip_path = download_geonames(GEONAMES_URL, cache_path)

    # Some stores have ISO2 codes but no GeoNames codes. countryInfo.txt maps one
    # to the other.
    geonameid_to_iso2 = read_country_info(
        download_geonames(COUNTRY_INFO_URL, cache_path)
    )

    examples: list[LabeledExample] = []

    with (
        zipfile.ZipFile(zip_path) as zf,
        zf.open("alternateNames.txt") as raw,
    ):
        text_stream = TextIOWrapper(raw, encoding="utf-8", errors="replace")
        reader = csv.reader(text_stream, delimiter="\t")
        for row in reader:
            ex = _parse_row(row, store, geonameid_to_iso2, selected_langs)
            if ex is not None:
                examples.append(ex)
                if limit is not None and len(examples) >= limit:
                    return examples

    return examples
