"""Donor scoping for OECD agency records."""

from resolvekit._core.model import ResolutionContext
from resolvekit._core.util.iso_codes import iso3_to_iso2

AGENCY_PREFIX = "org/oecd:agency:"


def agency_donor(entity_id: str) -> str | None:
    """Return the donor code in an OECD agency id, or None for other ids.

    National donors have ISO alpha-3 codes (``org/oecd:agency:NOR:7``) and
    multilateral donors numeric ones (``org/oecd:agency:1011:10``).
    """
    if not entity_id.startswith(AGENCY_PREFIX):
        return None
    return entity_id.removeprefix(AGENCY_PREFIX).split(":", 1)[0]


def context_names_donor(donor: str, context: ResolutionContext) -> bool:
    """Return whether the caller's country or parent context is *donor*."""
    return is_country(donor, context.country or "") or (
        f"country/{donor}" in (context.parent_ids or ())
    )


def is_country(donor: str, country: str) -> bool:
    """Return whether *country*, an alpha-2 or alpha-3 code, is the donor's."""
    return country.upper() in {donor, iso3_to_iso2(donor)}
