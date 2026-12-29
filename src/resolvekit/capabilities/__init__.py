"""Choose which matching behaviors a resolver runs."""

from resolvekit.capabilities._declarations import (
    Capability,
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FromRecords,
    FullTextSearch,
    FuzzyMatching,
    Match,
    Matcher,
    PreferTypes,
    Question,
    Records,
    Reject,
)
from resolvekit.capabilities._profile import (
    DomainProfile,
    Feature,
    MatcherProfile,
    ResolverProfile,
    ResolverSettings,
)

__all__ = [
    "Capability",
    "ConfidenceThreshold",
    "DefaultMatching",
    "DomainProfile",
    "ExactMatching",
    "Feature",
    "ForDomain",
    "FromRecords",
    "FullTextSearch",
    "FuzzyMatching",
    "Match",
    "Matcher",
    "MatcherProfile",
    "PreferTypes",
    "Question",
    "Records",
    "Reject",
    "ResolverProfile",
    "ResolverSettings",
]
