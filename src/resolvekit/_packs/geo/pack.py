"""Geo domain pack."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from resolvekit._core.engine import CodeOwner, CodeQuery, Constraint
from resolvekit._core.linking import Normalizer
from resolvekit._core.registry import (
    MatchingMethods,
    ParsePolicy,
    RecordRules,
    RoutingHints,
    SuggestRules,
)
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit._packs._calibrator import load_pack_calibrator
from resolvekit._packs._places import (
    BODY_TYPES,
    SMALL_PLACES,
    UNREPORTED_PLACES,
    small_place_scope,
)
from resolvekit._packs.geo.codes import find_codes
from resolvekit._packs.geo.constraints import GeoContainmentConstraint
from resolvekit._packs.geo.normalizer import GEO_CODE_COLUMNS, GeoNormalizer
from resolvekit._packs.geo.ordinary_words import is_ordinary_word
from resolvekit._packs.geo.short_input import short_input_blocked
from resolvekit._shared.constraints import (
    AttributeConstraint,
    TemporalConstraint,
    TypeConstraint,
)

if TYPE_CHECKING:
    from resolvekit._core.model import EntityRecord
    from resolvekit._core.model.query import ResolutionContext

# Geo normalization profile: conservative, preserves diacritics.
# Markdown/HTML preprocessing is on by default so real-world inputs like
# "**Italy**" or "&amp;Spain" resolve without manual pre-cleaning.
GEO_NORMALIZATION_PROFILE = NormalizationProfile(
    unicode_nfc=True,
    casefold=True,
    strip_whitespace=True,
    strip_punctuation=False,  # Preserve punctuation like "St. Louis"
    preserve_digits=True,
    strip_markdown_formatting=True,
    decode_html_entities=True,
)


def _parse_short_input_blocked(surface: str, context: ResolutionContext) -> bool:
    return short_input_blocked(surface, surface.strip().casefold(), context)


def _is_country_code(text: str, entity: EntityRecord) -> bool:
    """Whether *text*, a short name of *entity*, is a code and not an abbreviation.

    The names of two letters are codes, except those that people write for the
    country. The data has these with full stops too: "U.S." and "U.K.".
    """
    return (
        len(text) == 2
        and entity.entity_type == "geo.country"
        and all(name.value != f"{text[0]}.{text[1]}." for name in entity.names)
    )


def _is_sooner_acronym(text: str, entity_type: str) -> bool:
    """Whether *text* is 4 to 10 capitals, and the entity is smaller than a country."""
    shaped = 4 <= len(text) <= 10 and text.isupper() and "." not in text
    return shaped and entity_type in SMALL_PLACES


# Data Commons stores populated places at whatever administrative level it
# assigns, so a request for geo.city accepts every admin level. Blocs such as AU,
# ASEAN and ECOWAS are stored as geo.organization, so geo.continental_union and
# geo.region accept it. geo.country accepts only countries, so that "Georgia" is the
# US state only when the caller has not asked for a country.
_TYPE_COMPATIBILITY: Final = {
    "geo.city": SMALL_PLACES,
    "geo.continental_union": frozenset({"geo.organization"}),
    "geo.region": frozenset({"geo.organization"}),
}

_GEO_PARSE_POLICY = ParsePolicy(
    profile=GEO_NORMALIZATION_PROFILE,
    index_prefixes=small_place_scope,
    blocks_short_input=_parse_short_input_blocked,
    compatible_types=lambda t: _TYPE_COMPATIBILITY.get(t, frozenset()),
    spelling_types=frozenset({"geo.country"}),
    spelling_rivals=frozenset(
        {
            "geo.continent",
            "geo.continental_union",
            "geo.organization",
            "geo.region",
            "geo.subregion",
        }
    ),
    country_types=frozenset({"geo.country"}),
    place_types=SMALL_PLACES,
    excluded_types=UNREPORTED_PLACES,
    code_systems=("iso2", "iso3"),
    reads_as_code=_is_country_code,
    is_sooner_acronym=_is_sooner_acronym,
    is_ordinary_word=is_ordinary_word,
    tie_rank=0,
)


_GEO_RECORD_RULES = RecordRules(
    feature_schema_version="geo.features.v1",
    normalizer=GeoNormalizer(),
    code_columns=GEO_CODE_COLUMNS,
    name_profile=GEO_NORMALIZATION_PROFILE,
)

# Fuzzy matches on these types rank poorly.
_SKIP_FUZZY_TYPES = frozenset(
    {"geo.city", "geo.admin2", "geo.admin3", "geo.admin4", "geo.admin5"}
)

_GEO_SUGGEST_RULES = SuggestRules(
    # The prominence of a region is the sum over its member countries, normalized per
    # tier. Cities and admin tiers use Data Commons population, or else Wikidata
    # sitelinks.
    ranked_types=_SKIP_FUZZY_TYPES
    | {
        "geo.country",
        "geo.subregion",
        "geo.region",
        "geo.continental_union",
        "geo.admin1",
    },
    skip_fuzzy_types=_SKIP_FUZZY_TYPES,
)


class GeoPack:
    """Codes, filters and rules of places."""

    parse_policy = _GEO_PARSE_POLICY
    record_rules = _GEO_RECORD_RULES
    suggest_rules = _GEO_SUGGEST_RULES
    normalization_profile = GEO_NORMALIZATION_PROFILE
    merge_normalizer: Normalizer = GeoNormalizer()
    routing_hints = RoutingHints(
        type_prefixes=["geo"],
        # The UN and the EU have members, as places do, and are organizations.
        types_of_other_domains={"org": BODY_TYPES},
    )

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
            TypeConstraint("geo_type_constraint", compatibility=_TYPE_COMPATIBILITY),
            GeoContainmentConstraint(),
            TemporalConstraint("geo_temporal_constraint"),
            AttributeConstraint("geo_attribute_constraint"),
        ]
        self.calibrator = load_pack_calibrator(
            calibrator_path, self, builtin_domain="geo"
        )

    @property
    def pack_id(self) -> str:
        return "geo"

    def find_codes(self, asked: CodeQuery) -> list[CodeOwner]:
        """Return the places that have the text as a code."""
        return find_codes(asked)
