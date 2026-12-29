"""CLDR builder for canonical country names per language."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from benchmarks.build.sources._geo_common import _download
from benchmarks.core.kernel import Query
from resolvekit.calibration.adapters._cldr_source import read_cldr_territories
from resolvekit.calibration.adapters.cldr import (
    CLDR_URL,
    CLDR_VERSION,  # noqa: F401 (re-exported: benchmarks/build/__init__.py reads cldr.CLDR_VERSION)
)

if TYPE_CHECKING:
    from resolvekit.core.store import EntityStore

DEFAULT_LANGUAGES: tuple[str, ...] = ("en", "es", "fr", "de")


def build(
    *,
    store: EntityStore,
    limit: int | None = None,
    seed: int = 42,
    languages: list[str] | None = None,
    cache_dir: Path | None = None,
) -> list[Query]:
    del seed
    langs = tuple(languages) if languages is not None else DEFAULT_LANGUAGES

    zip_path = _download(url=CLDR_URL, cache_dir=cache_dir)

    rows: list[Query] = []
    seen: set[tuple[str, str, str]] = set()

    for lang in langs:
        for code, name in read_cldr_territories(zip_path, lang).items():
            if code.isdigit() or "-alt-" in code:
                continue

            entity_ids = store.lookup_code("iso2", code.lower())
            if not entity_ids:
                continue
            dcid = entity_ids[0]

            key = (lang, name.lower(), dcid)
            if key in seen:
                continue
            seen.add(key)

            capabilities = ("multilingual",) if lang != "en" else ()
            rows.append(
                Query(
                    query_id="",
                    text=name,
                    expected_ids=(dcid,),
                    language=lang,
                    entity_type="country",
                    category="canonical",
                    difficulty="easy",
                    capabilities=capabilities,
                    source="cldr",
                    notes=None,
                )
            )
            if limit is not None and len(rows) >= limit:
                return rows

    return rows
