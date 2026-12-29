"""Choose which matching behaviors a resolver runs."""

from resolvekit.capabilities._attributes import MatchAttributes
from resolvekit.capabilities._declarations import (
    Capability,
    ConfidenceThreshold,
    DefaultMatching,
    Entries,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
    Match,
    Matcher,
    PreferTypes,
)
from resolvekit.capabilities._profile import (
    DomainProfile,
    Feature,
    MatcherProfile,
    ResolverProfile,
    ResolverSettings,
)
from resolvekit.capabilities._semantic import EmbeddingModel, SemanticSearch

__all__ = [
    "Capability",
    "ConfidenceThreshold",
    "DefaultMatching",
    "DomainProfile",
    "EmbeddingModel",
    "Entries",
    "ExactMatching",
    "Feature",
    "ForDomain",
    "FullTextSearch",
    "FuzzyMatching",
    "Match",
    "MatchAttributes",
    "Matcher",
    "MatcherProfile",
    "PreferTypes",
    "ResolverProfile",
    "ResolverSettings",
    "SemanticSearch",
]
