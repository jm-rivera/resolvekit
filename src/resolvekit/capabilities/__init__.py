"""Choose which matching behaviors a resolver runs."""

from resolvekit.capabilities._declarations import (
    Capability,
    CompositeCapability,
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
)
from resolvekit.capabilities._profile import DomainProfile, Feature, ResolverProfile
from resolvekit.capabilities._source import SourceCapability

__all__ = [
    "Capability",
    "CompositeCapability",
    "ConfidenceThreshold",
    "DefaultMatching",
    "DomainProfile",
    "ExactMatching",
    "Feature",
    "ForDomain",
    "FullTextSearch",
    "FuzzyMatching",
    "ResolverProfile",
    "SourceCapability",
]
