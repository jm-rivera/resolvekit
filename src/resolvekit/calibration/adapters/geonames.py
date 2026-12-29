"""GeoNames alternateNames adapter."""

from __future__ import annotations

import csv
import zipfile
from io import TextIOWrapper
from pathlib import Path
from typing import TYPE_CHECKING, Any

from resolvekit.calibration.dataset import LabeledExample

if TYPE_CHECKING:
    from resolvekit.core.store import EntityStore

GEONAMES_URL = "https://download.geonames.org/export/dump/alternateNames.zip"
COUNTRY_INFO_URL = "https://download.geonames.org/export/dump/countryInfo.txt"

# Snapshot hashes for the GeoNames dumps above.
# These URLs are mutable (no version pin): refresh these constants whenever
# a fresh dump is intentionally pulled and the calibration data is rebuilt.
# Recompute with: shasum -a 256 <cached-file>
_GEONAMES_ALTNAMES_SHA256 = (
    "sha256:93bf4316dc45df81e883ad8d31dd6e73cb3c228a26881ac8689e2d3b4944988e"
)
_GEONAMES_COUNTRYINFO_SHA256 = (
    "sha256:79f8f59ea01cbb40438bf1856dd6c2ff201f03f8fc72d0530b2646aaf603ef04"
)

# Non-name isolanguage codes to skip
_SKIP_ISOLANGUAGES = frozenset(["link", "post", "iata", "icao", "faac", "wkdt", "unlc"])


_KNOWN_HASHES: dict[str, str] = {
    GEONAMES_URL: _GEONAMES_ALTNAMES_SHA256,
    COUNTRY_INFO_URL: _GEONAMES_COUNTRYINFO_SHA256,
}


def download_geonames(url: str, cache_dir: Path | None) -> Path:
    """Download one of the two pinned GeoNames files, or reuse the cached copy."""
    import pooch

    kwargs: dict[str, Any] = {
        "url": url,
        "known_hash": _KNOWN_HASHES[url],
    }
    if cache_dir is not None:
        kwargs["path"] = cache_dir

    path = pooch.retrieve(**kwargs)
    if isinstance(path, list):
        path = path[0]
    return Path(path)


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
