"""Org domain pack - full implementation."""

from __future__ import annotations

from collections.abc import Collection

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
)
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit._packs._artifacts import load_scoring_artifacts
from resolvekit._packs._places import UNREPORTED_PLACES, small_place_scope
from resolvekit._packs.org._company import may_name
from resolvekit._packs.org._donor import agency_donor
from resolvekit._packs.org.constraints import (
    CountryRelevanceConstraint,
    DonorScopeConstraint,
    OrgTemporalConstraint,
    OrgTypeConstraint,
    ParentOrgConstraint,
)
from resolvekit._packs.org.decision import OrgDecisionPolicy
from resolvekit._packs.org.feature_extractor import OrgFeatureExtractor
from resolvekit._packs.org.normalizer import ORG_CODE_COLUMNS, OrgNormalizer
from resolvekit._packs.org.scoring import OrgScorer
from resolvekit._packs.org.sources import (
    OrgAcronymSource,
    OrgExactCodeSource,
    OrgExactNameSource,
    OrgFoldedNameSource,
    OrgFTSSource,
    OrgFuzzySource,
    OrgSymSpellSource,
)
from resolvekit._shared.constraints import AttributeConstraint
from resolvekit._shared.sources.selection import select_sources
from resolvekit.capabilities import ExactMatching, FullTextSearch, FuzzyMatching
from resolvekit.capabilities._compiler import DomainPlan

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

_ORG_ARTIFACT_RULES = ArtifactRules(
    domain="org",
    spelling_parameter=lambda _module: "symspell_dict_paths",
    fuzzy_retrieval={
        "available": (
            "conditional",
            "Org spelling retrieval depends on query eligibility",
        ),
        "partial": (
            "partial",
            "Org fuzzy retrieval depends on spelling dictionary coverage",
        ),
        "unavailable": (
            "unavailable",
            "Org fuzzy retrieval requires a spelling dictionary",
        ),
    },
)


def _symspell_source(paths: list[str]) -> OrgSymSpellSource:
    source = OrgSymSpellSource(dictionary_path=paths[0] if paths else None)
    for path in paths[1:]:
        source.load_additional_dictionary(path)
    return source


class OrgPack:
    """Organization domain pack.

    Key differences from GeoPack:
    - Acronyms have their own source
    - Parent org context support
    - Stricter ambiguity detection for acronyms
    - Country relevance as soft constraint
    """

    parse_policy = _ORG_PARSE_POLICY
    record_rules = _ORG_RECORD_RULES
    artifact_rules = _ORG_ARTIFACT_RULES
    GROUP_ENTITY_TYPES: frozenset[str] = frozenset()

    def __init__(
        self,
        symspell_dict_path: str | None = None,
        calibrator_path: str | None = None,
        model_path: str | None = None,
        *,
        symspell_dict_paths: list[str] | None = None,
        plan: DomainPlan | None = None,
    ):
        paths = symspell_dict_paths
        if paths is None:
            paths = [symspell_dict_path] if symspell_dict_path else []

        self._sources = select_sources(
            [
                (
                    ExactMatching,
                    lambda: (
                        OrgExactCodeSource(),
                        OrgExactNameSource(),
                        OrgAcronymSource(),
                    ),
                ),
                (
                    FuzzyMatching,
                    lambda: (OrgFoldedNameSource(), _symspell_source(paths)),
                ),
                (FullTextSearch, lambda: (OrgFTSSource(),)),
                (FuzzyMatching, lambda: (OrgFuzzySource(),)),
            ],
            plan,
        )

        self._constraints: list[Constraint] = [
            OrgTypeConstraint(),
            DonorScopeConstraint(),
            ParentOrgConstraint(),
            OrgTemporalConstraint(),
            CountryRelevanceConstraint(),
            AttributeConstraint("org_attribute_constraint"),
        ]

        self._feature_extractor: FeatureExtractor = OrgFeatureExtractor()

        artifacts = load_scoring_artifacts(
            model_path=model_path,
            calibrator_path=calibrator_path,
            pack=self,
            builtin_domain="org",
        )
        self._scorer = OrgScorer(model=artifacts.model, calibrator=artifacts.calibrator)

        t = self._scorer.decision_thresholds
        self._decision_policy: DecisionPolicy = OrgDecisionPolicy(
            score_threshold=t.score_threshold,
            min_gap=t.min_gap,
        )

        self._routing_hints = RoutingHints(
            type_prefixes=["org"],
            abbreviations_in_capitals=True,
            # org has no country relation prefixes
        )

        self._merge_normalizer: Normalizer = OrgNormalizer()

    @property
    def pack_id(self) -> str:
        return "org"

    @property
    def group_entity_types(self) -> frozenset[str]:
        return self.GROUP_ENTITY_TYPES

    @property
    def normalization_profile(self) -> NormalizationProfile:
        return ORG_NORMALIZATION_PROFILE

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
    def scorer(self) -> OrgScorer:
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
        """Org pack has no candidate ordering opinion; always returns None."""
        return None
