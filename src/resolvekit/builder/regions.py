"""Names of regions, and the countries that areas are in, from ``data/regions.yaml``.

The ``enrich`` pipeline stage runs these steps on the staging database, and
``scripts.data_maintenance.refresh_regions`` on the packaged geo.regions.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator

from resolvekit._core.store.name_index import WHOLE_NAME
from resolvekit._core.util.iso_codes import iso3_to_iso2
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit.builder.pipeline.contribution import (
    GraphContribution,
    name_row,
    relation_row,
)
from resolvekit.builder.source_files import (
    EntityId,
    NamesByLanguage,
    SourceModel,
    read_source,
)
from resolvekit.builder.sqlite.context import connect_sqlite

_REGIONS_YAML_PATH = Path(__file__).parent / "data" / "regions.yaml"


def _check_iso3(code: str) -> str:
    if iso3_to_iso2(code) is None:
        raise ValueError(f"{code!r} is no ISO 3166-1 alpha-3 code. Correct it")
    return code


class Regions(SourceModel):
    """The sections of ``regions.yaml``, by entity ID."""

    version: int
    names: dict[EntityId, NamesByLanguage]
    countries: dict[EntityId, Annotated[str, AfterValidator(_check_iso3)]]


@cache
def load_regions() -> Regions:
    """Read the regions file, cached for the process.

    Raises:
        SourceFileError: If the file breaks a rule. It holds every problem found.
    """
    return read_source(_REGIONS_YAML_PATH, Regions)


def build_region_contribution(db_path: Path) -> GraphContribution:
    """Compute the names of regions and the country of each area (pure read).

    An area gets a ``contained_in`` link to its country and the attribute
    ``country_code``. Entries for records that the database lacks are left out.
    """
    regions = load_regions()
    with connect_sqlite(db_path) as conn:
        english = dict(conn.execute("SELECT entity_id, canonical_name FROM entities"))
    normalize = TextNormalizer().normalize
    areas = [
        (area, iso3) for area, iso3 in regions.countries.items() if area in english
    ]
    return GraphContribution(
        names=[
            name_row(
                region,
                name,
                value_norm=normalize(name),
                name_kind=_name_kind(name, lang, english[region]),
                lang=lang,
                is_preferred=int(lang != "en" and name == names[0]),
            )
            for region, by_language in regions.names.items()
            if region in english
            for lang, names in by_language.items()
            for name in names
        ],
        relations=[
            relation_row(area, "contained_in", f"country/{iso3}")
            for area, iso3 in areas
        ],
        entity_attrs=[
            {
                "entity_id": area,
                "attrs": {"country_code": iso3_to_iso2(iso3)},
            }
            for area, iso3 in areas
        ],
    )


def _name_kind(name: str, lang: str, english: str) -> str:
    """Return the kind of a name: whole, unless it is English or spelled the same."""
    if lang == "en" or name.casefold() == english.casefold():
        return "alias"
    return WHOLE_NAME
