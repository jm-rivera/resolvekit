"""Donor scoping for OECD agency records."""

AGENCY_PREFIX = "org/oecd:agency:"


def agency_donor(entity_id: str) -> str | None:
    """Return the donor code in an OECD agency id, or None for other ids.

    National donors have ISO alpha-3 codes (``org/oecd:agency:NOR:7``) and
    multilateral donors numeric ones (``org/oecd:agency:1011:10``).
    """
    if not entity_id.startswith(AGENCY_PREFIX):
        return None
    return entity_id.removeprefix(AGENCY_PREFIX).split(":", 1)[0]
