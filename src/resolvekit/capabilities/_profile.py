"""Cached, immutable inspection of configured behavior and data availability."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from resolvekit.core.engine.router import RoutingMode
    from resolvekit.core.util.normalization import NormalizationProfile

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
    # The path of each declared capability that brings its own methods.
    extensions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolverSettings:
    """The options a resolver was opened with that apply to all its domains.

    Attributes:
        routing_mode: How queries are dispatched across domains.
        max_query_length: Length at which a query is truncated.
        default_timeout: Time budget of a call without ``timeout=``, in seconds.
        default_to: Output of a call without ``to=``. A tuple is a fallback chain.
        on_missing: Miss policy of ``default_to``.
        normalizer: Normalization profile of a ``TextNormalizer``, or the class
            name of a custom normalizer. Each domain also applies its own
            normalization.
        blocklist_size: Number of blocked forms. 0 means the blocklist is off,
            and ``None`` that a custom blocklist class decides what is blocked.
            ``parse()`` always applies the default blocklist.
        default_blocklist: Whether the blocked forms are the default ones.
    """

    routing_mode: RoutingMode
    max_query_length: int
    default_timeout: float | None
    default_to: str | tuple[str, ...] | None
    on_missing: Literal["raise", "null", "auto"]
    normalizer: NormalizationProfile | str
    blocklist_size: int | None
    default_blocklist: bool


@dataclass(frozen=True, slots=True)
class ResolverProfile:
    """Configured behavior across a resolver's domains.

    ``settings`` is set on every ``Resolver.profile``.
    """

    domains: Mapping[str, DomainProfile]
    parsing: Feature
    explicit_code_lookup: Feature
    suggestions: Feature
    custom_matching: Feature
    settings: ResolverSettings | None = None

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
