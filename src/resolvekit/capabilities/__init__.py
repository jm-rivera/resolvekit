"""Choose which matching behaviors a resolver runs."""

from resolvekit.capabilities._declarations import (
    Capability,
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    FullTextSearch,
    FuzzyMatching,
)
from resolvekit.capabilities._profile import DomainProfile, Feature, ResolverProfile

__all__ = [
    "Capability",
    "ConfidenceThreshold",
    "DefaultMatching",
    "DomainProfile",
    "ExactMatching",
    "Feature",
    "FullTextSearch",
    "FuzzyMatching",
    "ResolverProfile",
]
