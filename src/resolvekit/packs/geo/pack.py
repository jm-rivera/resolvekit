"""Geo domain pack - full implementation."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from resolvekit.capabilities import ExactMatching, FullTextSearch, FuzzyMatching
from resolvekit.capabilities._compiler import DomainPlan
from resolvekit.core.engine import (
    CandidateSource,
    Constraint,
    DecisionPolicy,
    FeatureExtractor,
    PipelineConfig,
    StopCondition,
)
from resolvekit.core.linking import Normalizer
from resolvekit.core.registry import ParsePolicy, RoutingHints
from resolvekit.core.util.normalization import NormalizationProfile
from resolvekit.packs._artifacts import load_scoring_artifacts
from resolvekit.packs.geo._specificity import geo_candidate_ordering_key
from resolvekit.packs.geo.constraints import (
    GeoContainmentConstraint,
    GeoMembershipConstraint,
    GeoTemporalConstraint,
    GeoTypeConstraint,
)
from resolvekit.packs.geo.constraints.redirects import GeoRedirectConstraint
from resolvekit.packs.geo.constraints.type_constraint import _GEO_TYPE_COMPATIBILITY
from resolvekit.packs.geo.decision import GeoDecisionPolicy
from resolvekit.packs.geo.extractor import GeoFeatureExtractor
from resolvekit.packs.geo.normalizer import GeoNormalizer
from resolvekit.packs.geo.routing import geo_scoring_fn
from resolvekit.packs.geo.scoring import GeoScorer
from resolvekit.packs.geo.sources import (
    GeoExactCodeSource,
    GeoExactNameSource,
    GeoFoldedNameSource,
    GeoFTSSource,
    GeoFuzzyRetrievalSource,
    GeoFuzzySource,
    GeoOptionalPhraseSource,
    GeoSymSpellSource,
)
from resolvekit.packs.geo.sources._short_input import short_input_blocked
from resolvekit.packs.geo.sources.folded_name import FOLDED_NAME_SOURCE
from resolvekit.packs.geo.sources.optional_phrase import (
    OPTIONAL_PHRASE_RAW_SCORE,
    OPTIONAL_PHRASE_SOURCE,
)
from resolvekit.packs.geo.sources.symspell import (
    _SMALL_ENTITY_TYPE_PREFIXES,
    _is_small_only_entity_types,
)

if TYPE_CHECKING:
    from resolvekit.core.model.query import ResolutionContext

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


def _parse_index_prefixes(
    entity_types: frozenset[str] | None,
) -> frozenset[str] | None:
    return (
        _SMALL_ENTITY_TYPE_PREFIXES
        if _is_small_only_entity_types(entity_types)
        else None
    )


def _parse_short_input_blocked(surface: str, context: ResolutionContext) -> bool:
    return short_input_blocked(surface, surface.strip().casefold(), context)


_GEO_PARSE_POLICY = ParsePolicy(
    profile=GEO_NORMALIZATION_PROFILE,
    index_prefixes=_parse_index_prefixes,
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
)

# Skip downstream retrieval when early sources already produced a decisive hit.
# Evaluated in generation phase against raw evidence scores (before scoring/calibration).
# exact_code emits raw 1.0; exact_name emits raw 1.0 (canonical) or 0.95 (alias).
GEO_PIPELINE_CONFIG = PipelineConfig(
    stop_conditions=[
        # exact_code is decisive regardless of candidate count: ISO code lookup
        # returning multiple entities reflects a real collision (e.g. deprecated
        # codes) that downstream fuzzy sources cannot disambiguate.
        StopCondition(
            name="exact_code_decisive",
            source_name="geo_exact_code",
            min_confidence=0.95,
            phase="generation",
        ),
        # exact_name short-circuits only when exactly one entity matches. Names
        # like "Saint Martin" (MAF/SXM) resolve to 2+ entities; those need
        # downstream sources to break the tie.
        StopCondition(
            name="exact_name_unambiguous",
            source_name="geo_exact_name",
            min_candidates=1,
            max_candidates=1,
            min_confidence=0.90,
            phase="generation",
        ),
        # A name that differs from the query only in its accents beats every
        # other correction, even when several entities share it. The source
        # itself adds the one exception, a country one edit away.
        StopCondition(
            name="folded_name_decisive",
            source_name=FOLDED_NAME_SOURCE,
            min_confidence=0.90,
            phase="generation",
        ),
        # The text after the phrase is a complete country name, so a similar
        # or longer name does not compete with it.
        StopCondition(
            name="optional_phrase_decisive",
            source_name=OPTIONAL_PHRASE_SOURCE,
            min_confidence=OPTIONAL_PHRASE_RAW_SCORE,
            phase="generation",
        ),
    ]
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


class GeoPack:
    """Geo domain pack.

    Provides geo-specific:
    - Candidate sources (exact code, exact name, FTS, fuzzy, symspell)
    - Constraints (type, containment, temporal, membership)
    - Feature schema (GeoFeaturesV1)
    - Scorer and decision policy

    SymSpell indexes are split into two independent lazily-built groups:

    SMALL group (countries, admin1, regions, continents, continental unions):
        Few thousand terms — tiny memory footprint, always built at full params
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
    DATAPACK_DIR: Path = Path(__file__).parent / "data"
    GROUP_ENTITY_TYPES: frozenset[str] = frozenset(
        {"geo.organization", "geo.continental_union"}
    )

    # Module IDs that belong to the LARGE tier group.
    _LARGE_TIER_MODULE_IDS: frozenset[str] = frozenset(
        {"geo.admin2", "geo.admin3", "geo.admin4", "geo.admin5", "geo.cities"}
    )

    def __init__(
        self,
        symspell_dict_path: str | None = None,
        symspell_dict_paths: list[str] | None = None,
        symspell_dict_paths_small: list[str] | None = None,
        symspell_dict_paths_large: list[str] | None = None,
        calibrator_path: str | None = None,
        model_path: str | None = None,
        *,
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

        Legacy parameters (``symspell_dict_path`` / ``symspell_dict_paths``) are
        accepted for backward compat and treated as SMALL-group paths.

        Args:
            symspell_dict_path: Legacy scalar path (treated as SMALL group).
            symspell_dict_paths: Legacy list of paths (treated as SMALL group).
            symspell_dict_paths_small: Paths for the SMALL tier SymSpell index.
            symspell_dict_paths_large: Paths for the LARGE tier SymSpell index.
            calibrator_path: Optional path to a JSON calibrator file.
            model_path: Optional path to a JSON logistic scoring model file.
        """
        self._sources: list[CandidateSource] = []
        if plan is None or plan.includes(ExactMatching):
            self._sources.extend((GeoExactCodeSource(), GeoExactNameSource()))
        fuzzy: list[CandidateSource] = []
        if plan is None or plan.includes(FuzzyMatching):
            # Legacy paths refer to the small group when no split paths are supplied.
            small_paths = symspell_dict_paths_small
            if small_paths is None:
                small_paths = symspell_dict_paths
            if small_paths is None:
                small_paths = [symspell_dict_path] if symspell_dict_path else []
            small_pair = _build_symspell_pair(
                paths=small_paths,
                symspell_name="geo_symspell",
                fuzzy_name="geo_fuzzy_retrieval",
                large_tier=False,
            )
            folded_names = GeoFoldedNameSource(typos=small_pair[0])
            self._sources.append(folded_names)
            self._sources.append(GeoOptionalPhraseSource(folded_names))
            fuzzy.extend(small_pair)
            if symspell_dict_paths_large:
                large_pair = _build_symspell_pair(
                    paths=symspell_dict_paths_large,
                    symspell_name="geo_symspell_large",
                    fuzzy_name="geo_fuzzy_retrieval_large",
                    large_tier=True,
                )
                large_pair[0].share_gap_with(small_pair[0])
                fuzzy.extend(large_pair)
            fuzzy.append(GeoFuzzySource())
        if plan is None or plan.includes(FullTextSearch):
            self._sources.append(GeoFTSSource())
        self._sources.extend(fuzzy)

        self._constraints: list[Constraint] = [
            GeoTypeConstraint(),
            GeoContainmentConstraint(),
            GeoTemporalConstraint(),
            GeoMembershipConstraint(),
            GeoRedirectConstraint(),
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
            confidence_threshold=(
                plan.threshold
                if plan is not None and plan.threshold is not None
                else t.confidence_threshold
            ),
            min_gap=t.min_gap,
            exact_code_min_score=t.exact_code_min_score,
        )

        self._routing_hints = RoutingHints(
            type_prefixes=["geo"],
            keywords=[],
            scoring_fn=geo_scoring_fn,
            country_relation_prefixes=frozenset({"country/"}),
            country_scoped_type_prefixes=frozenset({"geo"}),
        )

        self._merge_normalizer: Normalizer = GeoNormalizer()

    @property
    def pack_id(self) -> str:
        return "geo"

    @property
    def group_entity_types(self) -> frozenset[str]:
        return self.GROUP_ENTITY_TYPES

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

    @property
    def config(self) -> PipelineConfig:
        return GEO_PIPELINE_CONFIG

    def candidate_ordering_key(self, entity_type: str) -> int | None:
        """Return specificity rank for a geo entity type.

        Lower rank = higher priority (country=0 precedes region=2).
        Returns None for unrecognized entity types.
        """
        return geo_candidate_ordering_key(entity_type)

    def get_source(self, name: str) -> CandidateSource | None:
        """Get a source by name."""
        return next((s for s in self.sources if s.name == name), None)
