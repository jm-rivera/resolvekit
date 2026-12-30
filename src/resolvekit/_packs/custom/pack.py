"""Generic domain pack, for every domain without a pack of its own."""

from __future__ import annotations

from resolvekit._core.engine import (
    CandidateSource,
    Constraint,
    DecisionPolicy,
    FeatureExtractor,
)
from resolvekit._core.linking import Normalizer
from resolvekit._core.model import ConstraintRole
from resolvekit._core.registry import (
    ArtifactRules,
    ParsePolicy,
    RecordRules,
    RoutingHints,
)
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit._packs._places import UNREPORTED_PLACES, small_place_scope
from resolvekit._packs.custom.decision import CustomDecisionPolicy
from resolvekit._packs.custom.extractor import _SCHEMA_VERSION, CustomFeatureExtractor
from resolvekit._packs.custom.normalizer import CustomNormalizer, CustomRecordNormalizer
from resolvekit._packs.custom.scoring import CustomScorer
from resolvekit._packs.custom.sources import (
    CustomExactCodeSource,
    CustomExactNameSource,
    CustomFoldedNameSource,
    CustomFTSSource,
    CustomFuzzyRetrievalSource,
    CustomFuzzySource,
)
from resolvekit._shared.constraints import AttributeConstraint, TypeConstraint
from resolvekit._shared.sources.selection import select_sources
from resolvekit.capabilities import ExactMatching, FullTextSearch, FuzzyMatching
from resolvekit.capabilities._compiler import DomainPlan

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
    feature_schema_version=_SCHEMA_VERSION,
    normalizer=CustomRecordNormalizer(),
)


class GenericPack:
    """Generic pack, for ``custom`` and every domain without a registered pack.

    Domain-agnostic sources, a heuristic scorer, and caller-supplied type scope,
    suitable for any programmatically-built record set (products, projects,
    custom entities, etc.).

    Sources (in pipeline order):
    1. CustomExactCodeSource          catch-all ``lookup_code_any``; raw 1.0
    2. CustomExactNameSource          canonical raw 1.0, alias raw 0.95
    3. CustomFTSSource                BM25 ranked FTS
    4. CustomFoldedNameSource         the owners of a name that ``parse()`` found
                                      without its accents; idle elsewhere
    5. CustomFuzzyRetrievalSource     generating brute-force RapidFuzz over the
                                      store's materialized name list; emits
                                      FUZZY-tier evidence so typo'd queries that
                                      FTS cannot tokenize-match still produce
                                      candidates.  Free on exact-name queries
                                      (skipped when exactly one entity has the
                                      text as its name).
                                      ``min_tier="exact"`` on a call keeps
                                      fuzzy-tier results out.
    6. CustomFuzzySource              reranks existing candidates with
                                      ``fuzzy_edit_sim`` / ``fuzzy_token_sim``
                                      signals (rerank phase)

    Args:
        symspell_dict_path: Accepted but ignored to satisfy factory introspection.
        calibrator_path: Accepted but ignored (no calibration for custom packs).
        model_path: Accepted but ignored (no ML model for custom packs).
        domain: The domain that the pack serves.
    """

    parse_policy = _CUSTOM_PARSE_POLICY
    record_rules = _CUSTOM_RECORD_RULES
    artifact_rules = ArtifactRules()
    GROUP_ENTITY_TYPES: frozenset[str] = frozenset()

    def __init__(
        self,
        symspell_dict_path: str | None = None,
        calibrator_path: str | None = None,
        model_path: str | None = None,
        *,
        plan: DomainPlan | None = None,
        domain: str = "custom",
    ) -> None:
        self._domain = domain

        def fuzzy() -> list[CandidateSource]:
            # Retrieval is off when the catalogue has too many names to compare.
            if plan is None or plan.fuzzy_retrieval:
                return [
                    CustomFoldedNameSource(),
                    CustomFuzzyRetrievalSource(),
                    CustomFuzzySource(),
                ]
            return [CustomFoldedNameSource(), CustomFuzzySource()]

        self._sources = select_sources(
            [
                (
                    ExactMatching,
                    lambda: (CustomExactCodeSource(), CustomExactNameSource()),
                ),
                (FullTextSearch, lambda: (CustomFTSSource(),)),
                (FuzzyMatching, fuzzy),
            ],
            plan,
        )

        self._constraints: list[Constraint] = [
            TypeConstraint("custom_type_constraint", role=ConstraintRole.TYPE_SCOPE),
            AttributeConstraint("custom_attribute_constraint"),
        ]

        self._feature_extractor: FeatureExtractor = CustomFeatureExtractor()

        self._scorer = CustomScorer()

        self._decision_policy: DecisionPolicy = CustomDecisionPolicy()

        self._routing_hints = RoutingHints(
            type_prefixes=[domain],
            holds_other_types=True,
        )

        self._merge_normalizer: Normalizer = CustomNormalizer()

    @property
    def pack_id(self) -> str:
        return self._domain

    @property
    def group_entity_types(self) -> frozenset[str]:
        return self.GROUP_ENTITY_TYPES

    @property
    def normalization_profile(self) -> NormalizationProfile:
        return CUSTOM_NORMALIZATION_PROFILE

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
    def scorer(self) -> CustomScorer:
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
        """Return None, so that custom types do not affect candidate order."""
        return None
