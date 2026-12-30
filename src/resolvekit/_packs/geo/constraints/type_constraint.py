"""Type constraint for geo entities."""

from resolvekit._core.model import ConstraintRole
from resolvekit._shared.constraints import TypeConstraint

# Data Commons stores populated places at whatever administrative level it
# assigns, so a request for geo.city accepts every admin level. Blocs such as AU,
# ASEAN and G20, and UN development groupings (LDCs, SIDS, LLDCs), are stored as
# geo.organization, so geo.continental_union and geo.region accept it.
# geo.country stays strict, so that "Georgia" resolves to the US state
# (geo.admin1) only when the caller has not asked for a country.
_GEO_TYPE_COMPATIBILITY: dict[str, frozenset[str]] = {
    "geo.city": frozenset(
        {
            "geo.city",
            "geo.admin1",
            "geo.admin2",
            "geo.admin3",
            "geo.admin4",
            "geo.admin5",
        }
    ),
    "geo.continental_union": frozenset({"geo.continental_union", "geo.organization"}),
    "geo.region": frozenset({"geo.region", "geo.organization"}),
    # geo.subregion has no entry, because it is never stored as geo.organization.
}


class GeoTypeConstraint(TypeConstraint):
    """Filter candidates by entity type.

    Hard constraint: removes candidates that don't match entity_types.

    Uses a geo-specific compatibility map so that semantic hints like
    geo.city also accept candidates stored at any admin level, and
    geo.continental_union also accepts candidates stored as geo.organization.
    geo.country remains strict.
    """

    def __init__(self) -> None:
        super().__init__(
            "geo_type_constraint",
            role=ConstraintRole.TYPE_SCOPE,
            compatibility=_GEO_TYPE_COMPATIBILITY,
        )
