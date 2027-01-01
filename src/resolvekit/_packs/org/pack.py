"""Org domain pack."""

from __future__ import annotations

from collections.abc import Collection

from resolvekit._core.engine import CodeOwner, CodeQuery, Constraint
from resolvekit._core.linking import Normalizer
from resolvekit._core.registry import (
    MatchingMethods,
    ParsePolicy,
    RecordRules,
    RoutingHints,
)
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit._packs._calibrator import load_pack_calibrator
from resolvekit._packs._places import UNREPORTED_PLACES, small_place_scope
from resolvekit._packs.org._company import may_name
from resolvekit._packs.org._donor import agency_donor
from resolvekit._packs.org.codes import find_codes
from resolvekit._packs.org.constraints import DonorScopeConstraint
from resolvekit._packs.org.normalizer import ORG_CODE_COLUMNS, OrgNormalizer
from resolvekit._shared.constraints import (
    AttributeConstraint,
    TemporalConstraint,
    TypeConstraint,
)

# Org normalization profile: aggressive, strips punctuation for matching
ORG_NORMALIZATION_PROFILE = NormalizationProfile(
    unicode_nfc=True,
    casefold=True,
    strip_whitespace=True,
    strip_punctuation=True,  # Strip punctuation like "AT&T" to "ATT"
    preserve_digits=True,
)


def _is_agency_of_no_country(owners: Collection[str], others: Collection[str]) -> bool:
    """Whether only agencies have a name, and the match is not one donor's.

    Agencies of multilateral donors count if a national agency has the name too.
    """
    donors = {agency_donor(entity_id) for entity_id in owners}
    if None in donors or not any(donor and donor.isalpha() for donor in donors):
        return False
    return len(donors | {agency_donor(entity_id) for entity_id in others}) > 1


_ORG_PARSE_POLICY = ParsePolicy(
    profile=ORG_NORMALIZATION_PROFILE,
    index_prefixes=small_place_scope,
    excluded_types=UNREPORTED_PLACES,
    is_common_name=_is_agency_of_no_country,
    tie_rank=1,
)

_ORG_RECORD_RULES = RecordRules(
    feature_schema_version="org.features.v1",
    normalizer=OrgNormalizer(),
    code_columns=ORG_CODE_COLUMNS,
    name_profile=ORG_NORMALIZATION_PROFILE,
    may_link=may_name,
)


class OrgPack:
    """Codes, filters and rules of organizations."""

    parse_policy = _ORG_PARSE_POLICY
    record_rules = _ORG_RECORD_RULES
    normalization_profile = ORG_NORMALIZATION_PROFILE
    merge_normalizer: Normalizer = OrgNormalizer()
    routing_hints = RoutingHints(type_prefixes=["org"])

    def __init__(
        self,
        *,
        calibrator_path: str | None = None,
        methods: MatchingMethods | None = None,
    ) -> None:
        """Create the pack.

        Args:
            calibrator_path: The JSON file of a calibrator.
            methods: How names match. None uses every method.
        """
        self.methods = methods or MatchingMethods()
        self.constraints: list[Constraint] = [
            TypeConstraint("org_type_constraint"),
            DonorScopeConstraint(),
            TemporalConstraint("org_temporal_constraint"),
            AttributeConstraint("org_attribute_constraint"),
        ]
        self.calibrator = load_pack_calibrator(
            calibrator_path, pack_id=self.pack_id, builtin_domain="org"
        )

    @property
    def pack_id(self) -> str:
        return "org"

    def find_codes(self, asked: CodeQuery) -> list[CodeOwner]:
        """Return the organizations that have the text as a code."""
        return find_codes(asked)
