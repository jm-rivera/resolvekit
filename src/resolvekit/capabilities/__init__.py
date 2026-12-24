"""Choose which matching behaviors a resolver runs."""

from resolvekit.capabilities._declarations import (
    Capability,
    ConfidenceThreshold,
    DefaultMatching,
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
)

__all__ = [
    "Capability",
    "ConfidenceThreshold",
    "DefaultMatching",
    "DomainProfile",
    "ExactMatching",
    "Feature",
    "ForDomain",
    "FullTextSearch",
    "FuzzyMatching",
    "Match",
    "Matcher",
    "MatcherProfile",
    "PreferTypes",
    "ResolverProfile",
]
