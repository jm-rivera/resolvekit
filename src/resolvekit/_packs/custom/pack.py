"""Generic domain pack, for every domain without a pack of its own."""

from __future__ import annotations

from resolvekit._core.engine import CodeOwner, CodeQuery, Constraint
from resolvekit._core.linking import Normalizer
from resolvekit._core.registry import (
    MatchingMethods,
    ParsePolicy,
    RecordRules,
    RoutingHints,
)
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit._packs._places import UNREPORTED_PLACES, small_place_scope
from resolvekit._packs.custom.codes import find_codes
from resolvekit._packs.custom.constraints import CustomTemporalConstraint
from resolvekit._packs.custom.normalizer import CustomNormalizer, CustomRecordNormalizer
from resolvekit._shared.constraints import AttributeConstraint, TypeConstraint

# NFC, casefold and whitespace collapse.
# No punctuation stripping (user data may have meaningful punctuation like
# "A-1" product codes) and no diacritics removal (names may use them).
CUSTOM_NORMALIZATION_PROFILE = NormalizationProfile(
    unicode_nfc=True,
    casefold=True,
    strip_whitespace=True,
    strip_punctuation=False,
    preserve_digits=True,
)

_CUSTOM_PARSE_POLICY = ParsePolicy(
    profile=CUSTOM_NORMALIZATION_PROFILE,
    index_prefixes=small_place_scope,
    excluded_types=UNREPORTED_PLACES,
)

_CUSTOM_RECORD_RULES = RecordRules(
    feature_schema_version="custom.features.v1", normalizer=CustomRecordNormalizer()
)


class GenericPack:
    """Generic pack, for ``custom`` and every domain without a registered pack."""

    parse_policy = _CUSTOM_PARSE_POLICY
    record_rules = _CUSTOM_RECORD_RULES
    normalization_profile = CUSTOM_NORMALIZATION_PROFILE
    merge_normalizer: Normalizer = CustomNormalizer()
    calibrator = None

    def __init__(
        self, *, methods: MatchingMethods | None = None, domain: str = "custom"
    ) -> None:
        """Create the pack.

        Args:
            methods: How names match. None uses every method.
            domain: The domain that the pack serves.
        """
        self._domain = domain
        self.methods = methods or MatchingMethods()
        self.constraints: list[Constraint] = [
            TypeConstraint("custom_type_constraint"),
            CustomTemporalConstraint("custom_temporal_constraint"),
            AttributeConstraint("custom_attribute_constraint"),
        ]
        self.routing_hints = RoutingHints(
            type_prefixes=[domain], holds_other_types=True
        )

    @property
    def pack_id(self) -> str:
        return self._domain

    def find_codes(self, asked: CodeQuery) -> list[CodeOwner]:
        """Return the records that have the text as a code."""
        return find_codes(asked)
