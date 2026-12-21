"""Compile declarations into one immutable execution plan per active domain."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from importlib.util import find_spec
from types import MappingProxyType
from typing import TYPE_CHECKING

from resolvekit.capabilities._declarations import (
    Capability,
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
    freeze_capabilities,
)
from resolvekit.capabilities._profile import (
    Availability,
    DomainProfile,
    Feature,
    ResolverProfile,
)
from resolvekit.core.engine.decision import ThresholdDecisionPolicy
from resolvekit.core.engine.suggest_rank import FUZZY_AUTO_MAX_NAMES
from resolvekit.shared.scoring_base import PackScorer

if TYPE_CHECKING:
    from resolvekit.core.registry import DomainPack

__all__ = [
    "CompiledCapabilities",
    "DomainAvailability",
    "DomainPlan",
    "compile_capabilities",
    "freeze_capabilities",
]

type Matching = type[ExactMatching] | type[FullTextSearch] | type[FuzzyMatching]

_DEFAULT_MATCHERS: tuple[Matching, ...] = (ExactMatching, FullTextSearch, FuzzyMatching)
_MATCHING_IDS: Mapping[Matching, str] = MappingProxyType(
    {
        ExactMatching: "exact_matching",
        FullTextSearch: "full_text_search",
        FuzzyMatching: "fuzzy_matching",
    }
)


@dataclass(frozen=True, slots=True)
class DomainAvailability:
    """Store and artifact facts a loader can supply without materializing indexes."""

    fts: Availability = "unknown"
    spelling: Availability = "unknown"
    code_systems: frozenset[str] = frozenset()
    code_systems_complete: bool = False
    supports_selection: bool = True
    count_fuzzy_names: Callable[[], int | None] | None = None


@dataclass(frozen=True, slots=True)
class DomainPlan:
    """Pack-owned stages selected for one resolver open."""

    matchers: frozenset[Matching]
    threshold: float | None
    opaque_default: bool = False
    fuzzy_retrieval: bool = False

    def includes(self, matching: Matching) -> bool:
        return matching in self.matchers


@dataclass(frozen=True, slots=True)
class CompiledCapabilities:
    """One validated plan, with author diagnostics kept out of its identity."""

    plans: Mapping[str, DomainPlan]
    profile: ResolverProfile

    @property
    def identity(self) -> tuple[tuple[str, tuple[str, ...], float | None], ...]:
        """Canonical execution selection independent of declaration order."""
        return tuple(
            (
                domain,
                ("pack_default",)
                if plan.opaque_default
                else tuple(
                    _MATCHING_IDS[matcher]
                    for matcher in _DEFAULT_MATCHERS
                    if plan.includes(matcher)
                ),
                # 1 and 1.0 select the same threshold and must share an identity.
                None if plan.threshold is None else float(plan.threshold),
            )
            for domain, plan in sorted(self.plans.items())
        )

    def profile_for(self, packs: Mapping[str, DomainPack]) -> ResolverProfile:
        """Read the actual score basis and effective threshold from fresh packs."""
        profiles = dict(self.profile.domains)
        for domain, pack in packs.items():
            scorer = pack.scorer
            policy = pack.decision_policy
            profiles[domain] = replace(
                profiles[domain],
                score_basis=scorer.score_basis
                if isinstance(scorer, PackScorer)
                else "unknown",
                confidence_threshold=(
                    policy.confidence_threshold
                    if isinstance(policy, ThresholdDecisionPolicy)
                    else None
                ),
                early_accept=(
                    policy.early_accept_description
                    if isinstance(policy, ThresholdDecisionPolicy)
                    else None
                ),
            )
        return replace(self.profile, domains=profiles)


@dataclass(frozen=True, slots=True)
class _Located:
    declaration: Capability
    path: str
    domain: str | None = None

    def applies_to(self, domain: str) -> bool:
        return self.domain is None or self.domain == domain


def _locate_capabilities(capabilities: tuple[Capability, ...]) -> tuple[_Located, ...]:
    located = []
    for index, declaration in enumerate(freeze_capabilities(capabilities)):
        path = f"capabilities[{index}] → {type(declaration).__name__}"
        if not isinstance(declaration, ForDomain):
            located.append(_Located(declaration, path))
            continue
        scope_path = f"{path}({declaration.domain!r})"
        if not declaration.capabilities:
            raise ValueError(f"Empty domain scope at {scope_path}")
        for child_index, child in enumerate(declaration.capabilities):
            child_path = (
                f"{scope_path} → capabilities[{child_index}] → {type(child).__name__}"
            )
            if isinstance(child, ForDomain):
                raise ValueError(f"Nested domain scope at {child_path}")
            located.append(_Located(child, child_path, declaration.domain))
    return tuple(located)


def compile_capabilities(
    capabilities: tuple[Capability, ...],
    domains: Mapping[str, DomainAvailability],
    *,
    legacy_threshold: float | None = None,
) -> CompiledCapabilities:
    """Validate matching against store facts before building sources or policies."""
    selection = _locate_capabilities(capabilities)
    for located in selection:
        if located.domain is not None and located.domain not in domains:
            raise ValueError(
                f"Unknown active domain {located.domain!r} at {located.path}; "
                f"active domains: {', '.join(domains)}"
            )
    plans = {}
    profiles = {}
    for domain, availability in domains.items():
        plan, profile = _compile_domain(
            domain,
            availability,
            tuple(located for located in selection if located.applies_to(domain)),
            legacy_threshold,
        )
        plans[domain] = plan
        profiles[domain] = profile

    parsing_available = find_spec("ahocorasick_rs") is not None
    return CompiledCapabilities(
        MappingProxyType(plans),
        ResolverProfile(
            domains=profiles,
            parsing=Feature(
                True,
                "available" if parsing_available else "unavailable",
                parsing_available,
                (
                    "Span detection uses pack rules and linking uses this matching plan"
                    if parsing_available
                    else "Install the parsing extra to detect and link spans"
                ),
            ),
            explicit_code_lookup=Feature(
                True,
                "available",
                True,
                "Uses the stored code index independently of matching",
            ),
            suggestions=Feature(
                True,
                "conditional",
                True,
                "Uses independent prefix, token and optional fuzzy retrieval over stored names",
            ),
        ),
    )


def _compile_domain(
    domain: str,
    availability: DomainAvailability,
    selection: tuple[_Located, ...],
    legacy_threshold: float | None,
) -> tuple[DomainPlan, DomainProfile]:
    declarations: dict[Matching, str] = {}
    threshold = legacy_threshold
    threshold_path = (
        None if legacy_threshold is None else "confidence_threshold (legacy)"
    )
    explicit_fulltext = None
    for located in selection:
        declaration, path = located.declaration, located.path
        if type(declaration) is DefaultMatching:
            for matching in _DEFAULT_MATCHERS:
                _add_matching(
                    declarations, matching, f"{path} → {matching.__name__}", domain
                )
        elif (
            isinstance(declaration, (ExactMatching, FullTextSearch, FuzzyMatching))
            and type(declaration) in _DEFAULT_MATCHERS
        ):
            matching = type(declaration)
            _add_matching(declarations, matching, path, domain)
            if matching is FullTextSearch:
                explicit_fulltext = path
        elif type(declaration) is ConfidenceThreshold:
            if threshold_path is not None:
                raise ValueError(
                    f"Domain {domain!r} has two confidence thresholds: {threshold!r} from "
                    f"{threshold_path} and {declaration.value!r} from {path}. "
                    "Build each trial from the shared matchers and one threshold."
                )
            threshold = declaration.value
            threshold_path = path
        else:
            raise TypeError(f"Unsupported capability at {path}")

    if not availability.supports_selection:
        matching = [
            located
            for located in selection
            if type(located.declaration) is not ConfidenceThreshold
        ]
        if len(matching) != 1 or type(matching[0].declaration) is not DefaultMatching:
            raise ValueError(
                f"Domain {domain!r} supports only DefaultMatching(), "
                "with an optional ConfidenceThreshold"
            )
        unknown = Feature(
            None,
            "unknown",
            None,
            "Matching is owned by the pack",
            matching[0].path,
        )
        return (
            DomainPlan(frozenset(), threshold, opaque_default=True),
            DomainProfile(
                unknown,
                unknown,
                unknown,
                unknown,
                availability.code_systems,
                availability.code_systems_complete,
                confidence_threshold=threshold,
                threshold_declaration=threshold_path,
            ),
        )

    fuzzy = _fuzzy_feature(domain, availability, declarations.get(FuzzyMatching))
    if not (
        ExactMatching in declarations
        or (FullTextSearch in declarations and availability.fts != "unavailable")
        or fuzzy.enabled
    ):
        detail = ""
        if FullTextSearch in declarations and availability.fts == "unavailable":
            detail += f" Full-text index missing for {declarations[FullTextSearch]}."
        if fuzzy.declaration and not fuzzy.enabled:
            detail += f" {fuzzy.reason} ({fuzzy.declaration})."
        raise ValueError(f"Domain {domain!r} has no candidate generator.{detail}")

    if availability.fts == "unavailable" and explicit_fulltext is not None:
        raise ValueError(
            f"Domain {domain!r}: full-text index missing for {explicit_fulltext}"
        )

    plan = DomainPlan(
        frozenset(declarations),
        threshold,
        fuzzy_retrieval=bool(fuzzy.enabled),
    )
    profile = DomainProfile(
        exact_matching=_feature(declarations.get(ExactMatching), "available"),
        full_text_search=_feature(
            declarations.get(FullTextSearch),
            availability.fts,
            {
                "unavailable": "Full-text index is missing",
                "partial": "Only some stores have a full-text index",
                "unknown": "Full-text index availability is unknown",
            }.get(availability.fts),
        ),
        fuzzy_retrieval=fuzzy,
        fuzzy_reranking=_feature(
            declarations.get(FuzzyMatching),
            "conditional",
            "Requires existing candidates",
        ),
        code_systems=availability.code_systems,
        code_systems_complete=availability.code_systems_complete,
        confidence_threshold=threshold,
        threshold_declaration=threshold_path,
    )
    return plan, profile


def _add_matching(
    declarations: dict[Matching, str], matching: Matching, path: str, domain: str
) -> None:
    if matching in declarations:
        raise ValueError(
            f"Domain {domain!r} has duplicate {matching.__name__}: "
            f"{declarations[matching]} and {path}"
        )
    declarations[matching] = path


def _fuzzy_feature(
    domain: str, availability: DomainAvailability, path: str | None
) -> Feature:
    if domain in ("geo", "org"):
        return _feature(path, *_spelling_availability(domain, availability.spelling))
    if path is None:
        return _feature(None, "unknown")
    count = availability.count_fuzzy_names() if availability.count_fuzzy_names else None
    if count == 0:
        return _feature(
            path, "unavailable", "No names are available for fuzzy retrieval"
        )
    if count is not None and count > FUZZY_AUTO_MAX_NAMES:
        return _feature(
            path,
            "unavailable",
            f"Name count exceeds the {FUZZY_AUTO_MAX_NAMES:,}-name fuzzy retrieval cap",
        )
    return _feature(
        path,
        "conditional",
        f"Brute-force retrieval runs for eligible queries over at most {FUZZY_AUTO_MAX_NAMES:,} stored names",
    )


def _spelling_availability(
    domain: str, spelling: Availability
) -> tuple[Availability, str]:
    if domain == "org":
        if spelling == "unavailable":
            return "unavailable", "Org fuzzy retrieval requires a spelling dictionary"
        if spelling in ("unknown", "partial"):
            return (
                spelling,
                "Org fuzzy retrieval depends on spelling dictionary coverage",
            )
        return "conditional", "Org spelling retrieval depends on query eligibility"
    states: dict[str, tuple[Availability, str]] = {
        "unavailable": (
            "partial",
            "No Geo spelling dictionary is available; prefix fallback remains available",
        ),
        "partial": (
            "partial",
            "Geo spelling dictionaries cover only some modules; eligibility depends on query and tier",
        ),
        "unknown": (
            "unknown",
            "Geo spelling dictionary coverage is unknown; prefix fallback remains available",
        ),
    }
    return states.get(
        spelling,
        (
            "conditional",
            "Geo spelling retrieval depends on query eligibility and dictionary tier",
        ),
    )


def _feature(
    path: str | None, availability: Availability, reason: str | None = None
) -> Feature:
    return Feature(
        True,
        availability,
        path is not None and availability != "unavailable",
        reason
        if reason is not None or path is not None
        else "Capability was not selected",
        path,
    )
