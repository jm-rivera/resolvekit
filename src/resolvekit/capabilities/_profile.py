"""Cached, immutable inspection of configured behavior and data availability."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from resolvekit._core.util.normalization import NormalizationProfile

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


def _pickled(profile: CapabilityProfile | ResolverProfile) -> tuple[type, tuple]:
    """Return a profile in parts that pickle, because a read-only mapping does not."""
    values = (getattr(profile, field.name) for field in fields(profile))
    return type(profile), tuple(
        dict(value) if isinstance(value, MappingProxyType) else value
        for value in values
    )


@dataclass(frozen=True, slots=True)
class CapabilityProfile:
    """One custom capability whose answers count in a domain.

    Attributes:
        name: The name of the capability. A second one with the same name gets
            ``#2``. Results and explanations use this name.
        version: What identifies the code or model behind it.
        methods: Which of ``match``, ``search`` and ``rerank`` the resolver asks.
        overrides_stored: Whether its answers win over stored names.
        batch_size: The most questions that one call of a ``_bulk`` method gets.
        candidate_limit: The most candidates that ``rerank`` receives.
        hint_keys: The keys of ``context={"hints": {...}}`` that it reads.
        settings: The fields of the dataclass, with their values.
        declaration: Where the selection declares it.
    """

    name: str
    version: str | None
    methods: tuple[str, ...]
    overrides_stored: bool
    batch_size: int
    candidate_limit: int
    hint_keys: frozenset[str]
    settings: Mapping[str, object]
    declaration: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "settings", MappingProxyType(dict(self.settings)))

    __reduce__ = _pickled


@dataclass(frozen=True, slots=True)
class DomainProfile:
    """Matching behaviour for one active domain.

    Attributes:
        exact_matching: Whether codes match. Whole names always do.
        full_text_search: Whether part of a name matches.
        fuzzy_retrieval: Whether misspelt names match.
        code_systems: The code systems in the data.
        code_systems_complete: Whether ``code_systems`` lists all of them.
        score_basis: ``"agreement"`` if a score is the share of the text and the name
            that agree, and ``"calibrated"`` if a calibrator has changed it.
        preferred_types: The types of ``PreferTypes``, the first one preferred most.
        preference_declaration: Where the selection declares them.
        custom: The custom capabilities of the domain.
    """

    exact_matching: Feature
    full_text_search: Feature
    fuzzy_retrieval: Feature
    code_systems: frozenset[str]
    code_systems_complete: bool
    score_basis: str = "agreement"
    preferred_types: tuple[str, ...] = ()
    preference_declaration: str | None = None
    custom: tuple[CapabilityProfile, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolverSettings:
    """The options a resolver was opened with that apply to all its domains.

    Attributes:
        max_query_length: Length at which a query is truncated.
        default_timeout: Time budget of a call without ``timeout=``, in seconds.
        normalizer: Normalization profile of a ``TextNormalizer``, or the class
            name of a custom normalizer. Each domain also applies its own
            normalization.
        blocklist_size: Number of blocked forms. 0 means the blocklist is off,
            and ``None`` that a custom blocklist class decides what is blocked.
        default_blocklist: Whether the blocked forms are the default ones.
    """

    max_query_length: int
    default_timeout: float | None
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
    custom_capabilities: Feature
    settings: ResolverSettings | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "domains", MappingProxyType(dict(self.domains)))

    __reduce__ = _pickled

    def for_domain(self, domain: str) -> DomainProfile:
        """Return the profile for an active domain."""
        try:
            return self.domains[domain]
        except KeyError:
            raise ValueError(
                f"Unknown domain {domain!r}; active domains: {', '.join(self.domains)}"
            ) from None
