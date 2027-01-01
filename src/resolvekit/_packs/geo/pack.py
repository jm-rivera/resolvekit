"""Geo domain pack - full implementation."""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING, Final

from resolvekit._core.engine import (
    CandidateSource,
    Constraint,
    DecisionPolicy,
    FeatureExtractor,
)
from resolvekit._core.linking import Normalizer
from resolvekit._core.registry import (
    ArtifactRules,
    ParsePolicy,
    RecordRules,
    RoutingHints,
    SuggestRules,
)
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit._packs._artifacts import load_scoring_artifacts
from resolvekit._packs._places import (
    BODY_TYPES,
    UNREPORTED_PLACES,
    small_place_scope,
)
from resolvekit._packs.geo._specificity import geo_candidate_ordering_key
from resolvekit._packs.geo.constraints import (
    GeoContainmentConstraint,
    GeoTemporalConstraint,
    GeoTypeConstraint,
)
from resolvekit._packs.geo.constraints.redirects import GeoRedirectConstraint
from resolvekit._packs.geo.constraints.similar_countries import (
    GeoSimilarCountryConstraint,
)
from resolvekit._packs.geo.constraints.type_constraint import _GEO_TYPE_COMPATIBILITY
from resolvekit._packs.geo.decision import GeoDecisionPolicy
from resolvekit._packs.geo.extractor import GeoFeatureExtractor
from resolvekit._packs.geo.normalizer import GEO_CODE_COLUMNS, GeoNormalizer
from resolvekit._packs.geo.scoring import GeoScorer
from resolvekit._packs.geo.sources import (
    GeoExactCodeSource,
    GeoExactNameSource,
    GeoFoldedNameSource,
    GeoFTSSource,
    GeoFuzzyRetrievalSource,
    GeoFuzzySource,
    GeoOptionalPhraseSource,
    GeoSymSpellSource,
)
from resolvekit._packs.geo.sources._short_input import short_input_blocked
from resolvekit._shared.constraints import AttributeConstraint
from resolvekit._shared.sources.selection import select_sources
from resolvekit.capabilities import ExactMatching, FullTextSearch, FuzzyMatching
from resolvekit.capabilities._compiler import DomainPlan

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


_SMALL_PLACES: Final = frozenset({"geo.city", *(f"geo.admin{i}" for i in range(1, 6))})


def _is_sooner_acronym(text: str, entity_type: str) -> bool:
    """Whether *text* is 4 to 10 capitals, and the entity is smaller than a country."""
    shaped = 4 <= len(text) <= 10 and text.isupper() and "." not in text
    return shaped and entity_type in _SMALL_PLACES


_GEO_PARSE_POLICY = ParsePolicy(
    profile=GEO_NORMALIZATION_PROFILE,
    index_prefixes=small_place_scope,
    blocks_short_input=_parse_short_input_blocked,
    compatible_types=lambda t: _GEO_TYPE_COMPATIBILITY.get(t, frozenset()),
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
    excluded_types=UNREPORTED_PLACES,
    code_systems=("iso2", "iso3"),
    reads_as_code=_is_country_code,
    is_sooner_acronym=_is_sooner_acronym,
    # Geo has a calibrator and org does not.
    tie_rank=0,
)


_GEO_RECORD_RULES = RecordRules(
    feature_schema_version="geo.features.v1",
    normalizer=GeoNormalizer(),
    code_columns=GEO_CODE_COLUMNS,
    name_profile=GEO_NORMALIZATION_PROFILE,
)

_LARGE_TIER_MODULES = frozenset(
    {"geo.admin2", "geo.admin3", "geo.admin4", "geo.admin5", "geo.cities"}
)


def _spelling_parameter(module_id: str) -> str:
    tier = "large" if module_id in _LARGE_TIER_MODULES else "small"
    return f"symspell_dict_paths_{tier}"


_GEO_ARTIFACT_RULES = ArtifactRules(
    domain="geo",
    spelling_parameter=_spelling_parameter,
    fuzzy_retrieval={
        "available": (
            "conditional",
            "Geo spelling retrieval depends on query eligibility and dictionary tier",
        ),
        "partial": (
            "partial",
            "Geo spelling dictionaries cover only some modules; eligibility depends on query and tier",
        ),
        "unavailable": (
            "partial",
            "No Geo spelling dictionary is available; prefix fallback remains available",
        ),
    },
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


def _build_symspell_pair(
    *,
    paths: list[str],
    symspell_name: str,
    fuzzy_name: str,
    large_tier: bool,
) -> tuple[GeoSymSpellSource, GeoFuzzyRetrievalSource]:
    """Build a lazily-built SymSpell source and a fuzzy-retrieval source sharing it.

    Both use full params (prefix_length=7, max_edit_distance=2). The first path
    seeds the index; any remaining paths are loaded as additional dictionaries.
    The fuzzy-retrieval source shares the SymSpell index rather than loading its
    own copy.

    ``use_compiled_cache`` is enabled only for the LARGE tier (admin2-5 / cities,
    ~706k terms, ~1s text build, ~18MB file).  The SMALL tier builds in a few
    hundredths of a second and does not need it.  The fuzzy-retrieval source shares the
    provider's SymSpell instance and needs no separate flag.
    """
    symspell = GeoSymSpellSource(
        name=symspell_name,
        dictionary_path=paths[0] if paths else None,
        max_edit_distance=2,
        prefix_length=7,
        large_tier=large_tier,
        use_compiled_cache=large_tier,
    )
    for extra_path in paths[1:]:
        symspell.load_additional_dictionary(extra_path)

    fuzzy_retrieval = GeoFuzzyRetrievalSource(
        name=fuzzy_name,
        dictionary_path=None,
        large_tier=large_tier,
    )
    fuzzy_retrieval.share_symspell_from(symspell)
    return symspell, fuzzy_retrieval


def _fuzzy_sources(
    small_pair: tuple[GeoSymSpellSource, GeoFuzzyRetrievalSource],
    large_paths: list[str] | None,
) -> list[CandidateSource]:
    sources: list[CandidateSource] = [*small_pair]
    if large_paths:
        large_pair = _build_symspell_pair(
            paths=large_paths,
            symspell_name="geo_symspell_large",
            fuzzy_name="geo_fuzzy_retrieval_large",
            large_tier=True,
        )
        large_pair[0].share_gap_with(small_pair[0])
        sources.extend(large_pair)
    return [*sources, GeoFuzzySource()]


class GeoPack:
    """Geo domain pack.

    Provides geo-specific:
    - Candidate sources (exact code, exact name, FTS, fuzzy, symspell)
    - Constraints (type, containment, temporal, attributes)
    - Feature schema (GeoFeaturesV1)
    - Scorer and decision policy

    SymSpell indexes are split into two independent lazily-built groups:

    SMALL group (countries, admin1, regions, continents, continental unions):
        A few thousand terms with little memory use, always built at full params
        (prefix_length=7, max_edit_distance=2). Country typo recall depends only
        on this index.

    LARGE group (admin2, admin3, admin4, admin5, cities):
        ~720k terms. Also built at full params (7, 2) but
        only when a fuzzy query actually needs deep-admin/city matching. Since
        most queries resolve via exact/FTS before fuzzy is reached, and since
        the large tiers are opt-in/not-installed-by-default, this index often
        never builds in practice.

    Both indexes are built lazily and independently per-instance.
    """

    parse_policy = _GEO_PARSE_POLICY
    record_rules = _GEO_RECORD_RULES
    artifact_rules = _GEO_ARTIFACT_RULES
    suggest_rules = _GEO_SUGGEST_RULES

    def __init__(
        self,
        *,
        symspell_dict_paths_small: list[str] | None = None,
        symspell_dict_paths_large: list[str] | None = None,
        calibrator_path: str | None = None,
        model_path: str | None = None,
        plan: DomainPlan | None = None,
    ):
        """Initialize GeoPack.

        SymSpell dictionaries are split into two independently-lazy indexes:

        - SMALL index: countries, admin1, regions, continents, continental unions.
          Loaded from ``symspell_dict_paths_small``. Tiny memory; always at full
          params (prefix_length=7, max_edit_distance=2).

        - LARGE index: admin2-5 and cities. Loaded from
          ``symspell_dict_paths_large``. Built lazily on the first fuzzy query
          that actually needs it; often never built. Also full params (7, 2).

        Args:
            symspell_dict_paths_small: Paths for the SMALL tier SymSpell index.
            symspell_dict_paths_large: Paths for the LARGE tier SymSpell index.
            calibrator_path: Optional path to a JSON calibrator file.
            model_path: Optional path to a JSON logistic scoring model file.
        """

        @cache
        def small_pair() -> tuple[GeoSymSpellSource, GeoFuzzyRetrievalSource]:
            return _build_symspell_pair(
                paths=symspell_dict_paths_small or [],
                symspell_name="geo_symspell",
                fuzzy_name="geo_fuzzy_retrieval",
                large_tier=False,
            )

        def names_in_other_forms() -> tuple[CandidateSource, ...]:
            folded_names = GeoFoldedNameSource(typos=small_pair()[0])
            return folded_names, GeoOptionalPhraseSource(folded_names)

        self._sources = select_sources(
            [
                (ExactMatching, lambda: (GeoExactCodeSource(), GeoExactNameSource())),
                (FuzzyMatching, names_in_other_forms),
                (FullTextSearch, lambda: (GeoFTSSource(),)),
                (
                    FuzzyMatching,
                    lambda: _fuzzy_sources(small_pair(), symspell_dict_paths_large),
                ),
            ],
            plan,
        )

        self._constraints: list[Constraint] = [
            GeoTypeConstraint(),
            GeoContainmentConstraint(),
            GeoTemporalConstraint(),
            AttributeConstraint("geo_attribute_constraint"),
            GeoRedirectConstraint(),
            GeoSimilarCountryConstraint(),
        ]

        self._feature_extractor: FeatureExtractor = GeoFeatureExtractor()

        artifacts = load_scoring_artifacts(
            model_path=model_path,
            calibrator_path=calibrator_path,
            pack=self,
            builtin_domain="geo",
        )
        self._scorer = GeoScorer(model=artifacts.model, calibrator=artifacts.calibrator)

        t = self._scorer.decision_thresholds
        self._decision_policy: DecisionPolicy = GeoDecisionPolicy(
            score_threshold=t.score_threshold,
            min_gap=t.min_gap,
            exact_code_min_score=t.exact_code_min_score,
        )

        self._routing_hints = RoutingHints(
            type_prefixes=["geo"],
            # The UN and the EU have members, as places do, and are organizations.
            types_of_other_domains={"org": BODY_TYPES},
        )

        self._merge_normalizer: Normalizer = GeoNormalizer()

    @property
    def pack_id(self) -> str:
        return "geo"

    @property
    def normalization_profile(self) -> NormalizationProfile:
        return GEO_NORMALIZATION_PROFILE

    @property
    def sources(self) -> list[CandidateSource]:
        return self._sources

    @property
    def constraints(self) -> list[Constraint]:
        return self._constraints

    @property
    def feature_extractor(self) -> FeatureExtractor:
        return self._feature_extractor

    @property
    def scorer(self) -> GeoScorer:
        return self._scorer

    @property
    def decision_policy(self) -> DecisionPolicy:
        return self._decision_policy

    @property
    def routing_hints(self) -> RoutingHints:
        return self._routing_hints

    @property
    def merge_normalizer(self) -> Normalizer:
        return self._merge_normalizer

    def candidate_ordering_key(self, entity_type: str) -> int | None:
        """Return specificity rank for a geo entity type.

        Lower rank = higher priority (country=0 precedes region=2).
        Returns None for unrecognized entity types.
        """
        return geo_candidate_ordering_key(entity_type)
