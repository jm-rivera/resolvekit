"""Choose which matching behaviors a resolver runs."""

from resolvekit.capabilities._corrections import Corrections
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
    PreferTypes,
    Question,
    Reject,
)
from resolvekit.capabilities._profile import (
    CapabilityProfile,
    DomainProfile,
    Feature,
    ResolverProfile,
    ResolverSettings,
)

__all__ = [
    "Candidate",
    "Capability",
    "CapabilityProfile",
    "Catalogue",
    "Corrections",
    "DefaultMatching",
    "DomainProfile",
    "ExactMatching",
    "Fail",
    "Feature",
    "ForDomain",
    "FullTextSearch",
    "FuzzyMatching",
    "Match",
    "PreferTypes",
    "Question",
    "Reject",
    "ResolverProfile",
    "ResolverSettings",
]
