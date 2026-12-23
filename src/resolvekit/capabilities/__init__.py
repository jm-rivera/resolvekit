"""Choose which matching behaviors a resolver runs."""

from resolvekit.capabilities._declarations import (
    Capability,
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
    PreferTypes,
)
from resolvekit.capabilities._profile import DomainProfile, Feature, ResolverProfile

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
    "PreferTypes",
    "ResolverProfile",
]
