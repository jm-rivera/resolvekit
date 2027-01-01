"""Keep national agencies to the donor countries the caller names."""

from typing import override

from resolvekit._core.engine import Constraint
from resolvekit._core.model import ResolutionContext
from resolvekit._core.store import EntityStore
from resolvekit._core.util.iso_codes import ISO3_TO_ISO2
from resolvekit._packs.org._donor import agency_donor

_COUNTRY_PREFIX = "country/"


def _donor_countries(context: ResolutionContext) -> set[str]:
    return {
        parent.removeprefix(_COUNTRY_PREFIX)
        for parent in context.parent_ids or ()
        if parent.startswith(_COUNTRY_PREFIX)
    }


def _is_in_scope(entity_id: str, countries: set[str]) -> bool:
    donor = agency_donor(entity_id)
    return donor is None or not donor.isalpha() or donor in countries


class DonorScopeConstraint(Constraint):
    """Drop national OECD agencies of donors outside ``parent_ids``.

    "Ministry of Industry and Trade" names a ministry in many countries and a
    donor agency in only some. With ``parent_ids=["country/KEN"]`` the Czech
    ministry is no match, even when it is the only record of that name.

    ``country`` drops nothing, because an agency often works outside its own
    country. The matcher prefers the bodies of that country, so the key is accepted.
    Multilateral agencies and every other kind of organization stay, since they have
    no donor country.
    """

    context_keys = frozenset({"country", "parent_ids"})

    @property
    def name(self) -> str:
        return "org_donor_scope_constraint"

    def is_active(self, context: ResolutionContext) -> bool:
        return bool(_donor_countries(context))

    def keep(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> set[str]:
        countries = _donor_countries(context)
        return {eid for eid in entity_ids if _is_in_scope(eid, countries)}

    @override
    def accepts_parent(self, parent_id: str) -> bool:
        # The donor is read from the code, so the country needs no record.
        donors = _donor_countries(ResolutionContext(parent_ids=[parent_id]))
        return not donors.isdisjoint(ISO3_TO_ISO2)
