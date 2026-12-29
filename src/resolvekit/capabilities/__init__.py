"""Choose which matching behaviors a resolver runs."""

from resolvekit.capabilities._declarations import (
    Candidate,
    Capability,
    Catalogue,
    DefaultMatching,
    ExactMatching,
    Fail,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
    Match,
    Matcher,
    PreferTypes,
    Question,
    Reject,
)
from resolvekit.capabilities._profile import (
    CapabilityProfile,
    DomainProfile,
    Feature,
    MatcherProfile,
    ResolverProfile,
    ResolverSettings,
)

__all__ = [
    "Candidate",
    "Capability",
    "CapabilityProfile",
    "Catalogue",
    "DefaultMatching",
    "DomainProfile",
    "ExactMatching",
    "Fail",
    "Feature",
    "ForDomain",
    "FullTextSearch",
    "FuzzyMatching",
    "Match",
    "Matcher",
    "MatcherProfile",
    "PreferTypes",
    "Question",
    "Reject",
    "ResolverProfile",
    "ResolverSettings",
]
