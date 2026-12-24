"""Cached, immutable inspection of configured behavior and data availability."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

type Availability = Literal[
    "available", "unavailable", "conditional", "unknown", "partial"
]


@dataclass(frozen=True, slots=True)
class Feature:
    """Whether a feature is supported, available with these data, and enabled."""

    supported: bool | None
    availability: Availability
    enabled: bool | None
    reason: str | None = None
    declaration: str | None = None


@dataclass(frozen=True, slots=True)
class MatcherProfile:
    """One custom matcher whose answers are looked up in a domain.

    ``accept_from`` is the only threshold for its suggestions. The domain's
    ``confidence_threshold`` does not apply to them.
    """

    name: str
    evidence: Literal["exact", "inexact"]
    accept_from: float | None
    version: str | None
    declaration: str


@dataclass(frozen=True, slots=True)
class DomainProfile:
    """Matching and decision behavior for one active domain."""

    exact_matching: Feature
    full_text_search: Feature
    fuzzy_retrieval: Feature
    fuzzy_reranking: Feature
    code_systems: frozenset[str]
    code_systems_complete: bool
    confidence_threshold: float | None = None
    threshold_declaration: str | None = None
    threshold_scope: str = "Ordinary decision after any pack early-accept rules"
    score_basis: str = "unknown"
    early_accept: str | None = None
    preferred_types: tuple[str, ...] = ()
    preference_declaration: str | None = None
    matchers: tuple[MatcherProfile, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolverProfile:
    """Configured behavior across a resolver's domains."""

    domains: Mapping[str, DomainProfile]
    parsing: Feature
    explicit_code_lookup: Feature
    suggestions: Feature
    custom_matching: Feature

    def __post_init__(self) -> None:
        object.__setattr__(self, "domains", MappingProxyType(dict(self.domains)))

    def for_domain(self, domain: str) -> DomainProfile:
        """Return the profile for an active domain."""
        try:
            return self.domains[domain]
        except KeyError:
            raise ValueError(
                f"Unknown domain {domain!r}; active domains: {', '.join(self.domains)}"
            ) from None
