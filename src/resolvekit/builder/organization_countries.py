"""Give each organization that belongs to one country its ``country_code``.

A national agency has the country of its donor and a political party that of its list.
``builder/data/company_countries.yaml`` has the country that a company is registered in,
and the one whose government a data source belongs to. International bodies have none.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Self

from pydantic import Field, model_validator

from resolvekit._core.util.iso_codes import iso3_to_iso2
from resolvekit._packs.org._donor import agency_donor
from resolvekit.builder.pipeline.contribution import GraphContribution
from resolvekit.builder.source_files import (
    EntityId,
    SourceFileError,
    SourceModel,
    read_source,
    repeated_id_problems,
)
from resolvekit.builder.sqlite.context import connect_sqlite

_COMPANY_COUNTRIES_YAML = Path(__file__).parent / "data" / "company_countries.yaml"

# The Partido Nuevo Progresista, Popular Democrático and Independentista
# Puertorriqueño, by their codes in the list of the FEC.
_PUERTO_RICAN = frozenset({"NPP", "PPD", "PRI"})

_CountryCode = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


class _CompanyCountries(SourceModel):
    """``company_countries.yaml``: the IDs of companies and data sources by country."""

    countries: dict[_CountryCode, tuple[EntityId, ...]]
    data_sources: dict[_CountryCode, tuple[EntityId, ...]]

    @model_validator(mode="after")
    def _check(self) -> Self:
        sections = self.countries, self.data_sources
        listed = [one for by in sections for ids in by.values() for one in ids]
        if problems := repeated_id_problems(_COMPANY_COUNTRIES_YAML.name, listed):
            raise ValueError("; ".join(problems))
        return self


def load_company_countries() -> dict[str, str]:
    """Return the alpha-2 code of the country of each listed body, by entity ID.

    Raises:
        SourceFileError: If the file breaks a rule. It holds every problem found.
    """
    source = read_source(_COMPANY_COUNTRIES_YAML, _CompanyCountries)
    return {
        entity_id: code
        for by_country in (source.countries, source.data_sources)
        for code, ids in by_country.items()
        for entity_id in ids
    }


def build_country_contributions(
    databases: Mapping[str, Path],
) -> dict[str, GraphContribution]:
    """Give the organizations in the staging databases their country (pure read).

    All parties are from the list of the Federal Election Commission of the United
    States, which has the code of each and covers Puerto Rico.

    Raises:
        SourceFileError: If a company has no country in the source file.
    """
    contributions = {domain: GraphContribution() for domain in databases}
    if "org" not in databases:
        return contributions
    with connect_sqlite(databases["org"]) as conn:
        organizations = conn.execute(
            "SELECT entity_id, entity_type, (SELECT value FROM codes WHERE"
            " codes.entity_id = entities.entity_id AND system = 'fec:party')"
            " FROM entities ORDER BY entity_id"
        ).fetchall()
    listed = load_company_countries()
    countries: dict[str, str] = {}
    problems = []
    for entity_id, entity_type, party in organizations:
        donor = agency_donor(entity_id)
        if party is not None:
            country = "PR" if party in _PUERTO_RICAN else "US"
        elif donor is not None:
            country = iso3_to_iso2(donor)  # None for a multilateral donor.
        else:
            country = listed.get(entity_id)
        if country is not None:
            countries[entity_id] = country
        elif entity_type == "org.company":
            problems.append(
                f"{_COMPANY_COUNTRIES_YAML.name}: {entity_id} is missing. Add it under "
                "the country that it is registered in"
            )
    if problems:
        raise SourceFileError(problems)
    contributions["org"].entity_attrs = [
        {"entity_id": entity_id, "attrs": {"country_code": country}}
        for entity_id, country in countries.items()
    ]
    return contributions


__all__ = ["build_country_contributions", "load_company_countries"]
