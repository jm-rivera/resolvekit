"""Compile declarations into one immutable execution plan per active domain."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, fields, is_dataclass, replace
from itertools import count
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

from resolvekit.capabilities._declarations import (
    Capability,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
    PreferTypes,
    freeze_capabilities,
    is_custom,
)
from resolvekit.capabilities._profile import (
    Availability,
    CapabilityProfile,
    DomainProfile,
    Feature,
    ResolverProfile,
    ResolverSettings,
)
from resolvekit.core.engine.decision import ThresholdDecisionPolicy
from resolvekit.core.engine.suggest_rank import FUZZY_AUTO_MAX_NAMES
from resolvekit.shared.scoring_base import PackScorer

if TYPE_CHECKING:
    from resolvekit.core.engine.interfaces import DecisionPolicy
    from resolvekit.core.registry import DomainPack

__all__ = [
    "BoundCapability",
    "CompiledCapabilities",
    "DomainAvailability",
    "DomainPlan",
    "compile_capabilities",
    "freeze_capabilities",
]

type Matching = type[ExactMatching] | type[FullTextSearch] | type[FuzzyMatching]

_DEFAULT_METHODS: tuple[Matching, ...] = (ExactMatching, FullTextSearch, FuzzyMatching)
_RULES = (PreferTypes,)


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

    matching: frozenset[Matching]
    opaque_default: bool = False
    fuzzy_retrieval: bool = False
    preferred_types: tuple[str, ...] = ()

    def includes(self, matching: Matching) -> bool:
        return matching in self.matching


@dataclass(frozen=True, slots=True)
class BoundCapability:
    """A custom capability and the domains in which its answers are looked up.

    Attributes:
        capability: The object in the selection. What the resolver asks is what its
            ``open()`` yields.
        label: Its name in results. A second one with the same name gets ``#2``.
        domains: The domains in which its answers count.
        path: Where the selection declares it, for messages.
    """

    capability: Capability
    label: str
    domains: frozenset[str]
    path: str

    @property
    def settings(self) -> dict[str, object]:
        """The fields of the dataclass, with their values."""
        if not is_dataclass(self.capability):
            return {}
        return {
            one.name: getattr(self.capability, one.name)
            for one in fields(self.capability)
            if one.init
        }


@dataclass(frozen=True, slots=True)
class CompiledCapabilities:
    """One validated plan, with author diagnostics kept out of its identity."""

    plans: Mapping[str, DomainPlan]
    profile: ResolverProfile
    custom: tuple[BoundCapability, ...] = ()

    def hint_keys(self, domains: Collection[str]) -> frozenset[str]:
        """The hints that custom capabilities read in any of *domains*."""
        return frozenset().union(
            *(b.capability.hint_keys for b in self.custom if b.domains & set(domains))
        )

    @property
    def identity(self) -> tuple[tuple[object, ...], ...]:
        """Canonical execution selection independent of declaration order."""
        identity = []
        for domain, plan in sorted(self.plans.items()):
            families = (
                ("pack_default",)
                if plan.opaque_default
                else tuple(
                    capability().type
                    for capability in _DEFAULT_METHODS
                    if plan.includes(capability)
                )
            )
            # Present only when set, so other resolvers keep their fingerprint.
            preference = (plan.preferred_types,) if plan.preferred_types else ()
            identity.append((domain, families, *preference))
        return tuple(identity)

    @property
    def preferred_types(self) -> frozenset[tuple[str, str]]:
        """Each domain with a type it prefers among its own candidates."""
        return frozenset(
            (domain, kind)
            for domain, plan in self.plans.items()
            for kind in plan.preferred_types
        )

    def _custom_profiles(
        self, domain: str, methods: Mapping[str, tuple[str, ...]]
    ) -> tuple[CapabilityProfile, ...]:
        return tuple(
            CapabilityProfile(
                name=bound.label,
                version=bound.capability.version,
                methods=methods[bound.label],
                overrides_stored=bound.capability.overrides_stored,
                batch_size=bound.capability.batch_size,
                candidate_limit=bound.capability.candidate_limit,
                hint_keys=frozenset(bound.capability.hint_keys),
                settings=MappingProxyType(bound.settings),
                declaration=bound.path,
            )
            for bound in self.custom
            if domain in bound.domains
        )

    def profile_for(
        self,
        packs: Mapping[str, DomainPack],
        *,
        settings: ResolverSettings | None = None,
        decision_policies: Mapping[str, DecisionPolicy] | None = None,
        methods: Mapping[str, tuple[str, ...]] | None = None,
    ) -> ResolverProfile:
        """Add what is known only once the packs are open.

        That is the settings, the score basis and threshold of each effective pack,
        and the *methods* of each custom capability, by its label.
        """
        profiles = {
            domain: replace(
                profile, custom=self._custom_profiles(domain, methods or {})
            )
            for domain, profile in self.profile.domains.items()
        }
        for domain, pack in packs.items():
            scorer = pack.scorer
            policy = (
                pack.decision_policy
                if decision_policies is None
                else decision_policies[domain]
            )
            profiles[domain] = replace(
                profiles[domain],
                score_basis=scorer.score_basis
                if isinstance(scorer, PackScorer)
                else "unknown",
                threshold=(
                    policy.score_threshold
                    if isinstance(policy, ThresholdDecisionPolicy)
                    else None
                ),
                early_accept=(
                    policy.early_accept_description
                    if isinstance(policy, ThresholdDecisionPolicy)
                    else None
                ),
            )
        return replace(self.profile, domains=profiles, settings=settings)


@dataclass(frozen=True, slots=True)
class _Located:
    declaration: Capability
    path: str
    domain: str | None = None

    def applies_to(self, domain: str) -> bool:
        return self.domain is None or self.domain == domain


def _locate_capabilities(
    capabilities: tuple[Capability, ...], domains: Mapping[str, DomainAvailability]
) -> tuple[_Located, ...]:
    located = []

    def visit(
        selection: tuple[Capability, ...], parent: str, domain: str | None
    ) -> None:
        for index, declaration in enumerate(selection):
            path = f"{parent}[{index}] → {type(declaration).__name__}"
            if isinstance(declaration, ForDomain):
                path = f"{path}({declaration.domain!r})"
                if domain is not None:
                    raise ValueError(f"Nested domain scope at {path}")
                if declaration.domain not in domains:
                    raise ValueError(
                        f"Unknown active domain {declaration.domain!r} at {path}; "
                        f"active domains: {', '.join(domains)}"
                    )
                before = len(located)
                visit(
                    declaration.capabilities,
                    f"{path} → capabilities",
                    declaration.domain,
                )
                if len(located) == before:
                    raise ValueError(f"Empty domain scope at {path}")
            else:
                located.append(_Located(declaration, path, domain))

    visit(freeze_capabilities(capabilities), "capabilities", None)
    if located and all(
        type(item.declaration) in _RULES or is_custom(item.declaration)
        for item in located
    ):
        located.append(_Located(DefaultMatching(), "DefaultMatching (implied)"))
    return tuple(located)


def _effective[T: Capability](
    selection: tuple[_Located, ...], kind: type[T]
) -> tuple[T, str] | None:
    """The last declaration of a single-value rule, scoped ones first."""
    found = None
    for located in selection:
        if type(located.declaration) is kind and (
            found is None or located.domain is not None or found.domain is None
        ):
            found = located
    return None if found is None else (cast(T, found.declaration), found.path)


def _effective_matching(
    selection: tuple[_Located, ...], domain: str
) -> tuple[tuple[_Located, ...], dict[Matching, str]]:
    """The matching declarations of the domain's own scope, or the unscoped ones."""
    scoped, unscoped = [], []
    for located in selection:
        if type(located.declaration) not in _RULES and not is_custom(
            located.declaration
        ):
            (unscoped if located.domain is None else scoped).append(located)
    # Expand both, so that an overridden selection is still checked.
    unscoped_methods = _expand_matching(unscoped, domain)
    scoped_methods = _expand_matching(scoped, domain)
    if scoped:
        return tuple(scoped), scoped_methods
    return tuple(unscoped), unscoped_methods


def _expand_matching(selection: list[_Located], domain: str) -> dict[Matching, str]:
    """Map each matching method in one scope to the path that declares it."""
    methods: dict[Matching, str] = {}
    for located in selection:
        declaration, path = located.declaration, located.path
        if type(declaration) is DefaultMatching:
            for matching in _DEFAULT_METHODS:
                _add_matching(
                    methods, matching, f"{path} → {matching.__name__}", domain
                )
        elif type(declaration) in _DEFAULT_METHODS:
            _add_matching(methods, cast(Matching, type(declaration)), path, domain)
        else:
            raise TypeError(f"Unsupported capability at {path}")
    return methods


def _check_custom(capability: Capability, path: str) -> None:
    """Check what the author of a capability sets, before it is opened."""
    if not isinstance(capability.name, str) or not capability.name.strip():
        raise ValueError(f"{path} requires a nonempty name")
    version = capability.version
    if version is not None and (not isinstance(version, str) or not version.strip()):
        raise ValueError(f"{path} requires a nonempty version, or None")
    if type(capability.overrides_stored) is not bool:
        raise TypeError(f"overrides_stored of {path} must be True or False")
    for size in ("batch_size", "candidate_limit"):
        value = getattr(capability, size)
        if type(value) is not int or value < 1:
            raise ValueError(f"{path} requires a positive integer {size}")
    keys = capability.hint_keys
    if not isinstance(keys, (set, frozenset)) or not all(
        isinstance(key, str) and key.strip() for key in keys
    ):
        raise TypeError(f"hint_keys of {path} must be a set of nonempty strings")


def _bind_custom(
    selection: tuple[_Located, ...], domains: Mapping[str, DomainAvailability]
) -> tuple[BoundCapability, ...]:
    """Group the domains of equal capabilities, and give each group a label."""
    groups: list[tuple[_Located, set[str]]] = []
    for located in selection:
        if not is_custom(located.declaration):
            continue
        if type(located.declaration) is Capability:
            raise TypeError(f"Unsupported capability at {located.path}")
        _check_custom(located.declaration, located.path)
        added = {domain for domain in domains if located.applies_to(domain)}
        for first, scope in groups:
            if first.declaration == located.declaration:
                if scope & added:
                    raise ValueError(f"Duplicate: {first.path} and {located.path}")
                scope.update(added)
                break
        else:
            groups.append((located, added))
    names = {located.declaration.name for located, _ in groups}
    used: set[str] = set()
    bound = []
    for located, scope in groups:
        label = name = located.declaration.name
        # A numbered label must not be the name of another capability.
        numbered = (f"{name}#{number}" for number in count(2))
        while label in used or (label != name and label in names):
            label = next(numbered)
        used.add(label)
        bound.append(
            BoundCapability(located.declaration, label, frozenset(scope), located.path)
        )
    return tuple(bound)


def compile_capabilities(
    capabilities: tuple[Capability, ...],
    domains: Mapping[str, DomainAvailability],
) -> CompiledCapabilities:
    """Validate matching against store facts before building sources or policies.

    Raises:
        ValueError: If the selection is empty or not valid for these domains.
    """
    if not capabilities:
        raise ValueError(
            "capabilities is empty. Leave it out for the default matching, or list at "
            "least one capability, such as DefaultMatching()"
        )
    selection = _locate_capabilities(capabilities, domains)
    custom = _bind_custom(selection, domains)
    plans = {}
    profiles = {}
    for domain, availability in domains.items():
        plan, profile = _compile_domain(
            domain,
            availability,
            tuple(located for located in selection if located.applies_to(domain)),
        )
        plans[domain] = plan
        profiles[domain] = profile

    return CompiledCapabilities(
        MappingProxyType(plans),
        ResolverProfile(
            domains=profiles,
            parsing=Feature(
                True,
                "available",
                True,
                "Span detection uses pack rules and linking uses this matching plan",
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
            custom_capabilities=Feature(
                True,
                "available",
                bool(custom),
                "Used by resolve(), bulk(), parse(), parse_bulk() and the methods "
                "built on them. suggest() uses only rerank(). snap(), diagnostics, "
                "group labels and country= names in a context never use one. "
                "from_system= lookups and blocklisted texts use only those that "
                "override stored names",
            ),
        ),
        custom,
    )


def _compile_domain(
    domain: str,
    availability: DomainAvailability,
    selection: tuple[_Located, ...],
) -> tuple[DomainPlan, DomainProfile]:
    preference = _effective(selection, PreferTypes)
    types, types_path = (
        (preference[0].types, preference[1]) if preference else ((), None)
    )
    matching, declarations = _effective_matching(selection, domain)
    explicit_fulltext = next(
        (item.path for item in matching if type(item.declaration) is FullTextSearch),
        None,
    )
    if not availability.supports_selection:
        if len(matching) != 1 or type(matching[0].declaration) is not DefaultMatching:
            raise ValueError(
                f"Domain {domain!r} supports only DefaultMatching(), "
                "with an optional PreferTypes and capabilities of your own"
            )
        unknown = Feature(
            None,
            "unknown",
            None,
            "Matching is owned by the pack",
            matching[0].path,
        )
        return (
            DomainPlan(frozenset(), opaque_default=True, preferred_types=types),
            DomainProfile(
                unknown,
                unknown,
                unknown,
                unknown,
                availability.code_systems,
                availability.code_systems_complete,
                preferred_types=types,
                preference_declaration=types_path,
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
        fuzzy_retrieval=bool(fuzzy.enabled),
        preferred_types=types,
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
        preferred_types=types,
        preference_declaration=types_path,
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
    coverage: dict[Availability, tuple[Availability, str]] = {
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
    return coverage.get(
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
