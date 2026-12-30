"""Resolve free-text strings to canonical entity IDs.

Quick start (module-level)::

    import resolvekit
    resolvekit.resolve_id("United States")  # -> "country/USA"

Quick start (instance-level)::

    from resolvekit import Resolver

    resolver = Resolver.from_modules(module_ids=["geo.countries"])
    result = resolver.resolve("United States")
    print(result.entity_id)  # "country/USA"

With context hints::

    resolver = Resolver.from_modules(module_ids=["geo.countries"])
    result = resolver.resolve("Paris", context={"country": "FR"})
    # Typed alternative: context=ResolutionContext(country="FR")

With explanation::

    resolver = Resolver.from_modules(module_ids=["geo.countries"])
    result = resolver.resolve("US")
    scorecard = result.explain(verbosity="full")
    print(scorecard.as_text())
"""

import pkgutil
from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports as _lazy_exports
from resolvekit._lazy import load_core as _load_core

__path__ = pkgutil.extend_path(__path__, __name__)

from resolvekit._convenience import (
    bulk,
    configure,
    download,
    entity,
    group,
    group_of,
    groups,
    modules,
    override,
    parse,
    parse_bulk,
    resolve_id,
    suggest,
    to,
    warm,
)

# Importable but left out of ``__all__``. The ``x as x`` form marks them as
# intended re-exports.
from resolvekit._convenience import clear_cache as clear_cache
from resolvekit._convenience import default as default
from resolvekit._convenience import download_all as download_all
from resolvekit._convenience import reset as reset

# Share the call types with Resolver while retaining the facade's runtime defaults.
if TYPE_CHECKING:
    from resolvekit import catalogues as catalogues
    from resolvekit._version import __version__ as __version__
    from resolvekit.core.api import Resolver, ResolverSpec
    from resolvekit.core.api.groups import Group, GroupList, Membership
    from resolvekit.core.byod.result import AugmentResult
    from resolvekit.core.catalogue import Snapshot
    from resolvekit.core.errors import (
        AmbiguousGroupError,
        AmbiguousResolutionError,
        CorrectionsError,
        DataPackNotAvailableError,
        DownloadError,
        EntityNotFoundError,
        GroupCoverageError,
        GroupNotFoundError,
        GroupTermsWarning,
        NoModulesInstalledError,
        OutputMissingError,
        ResolutionError,
        ResolutionTimeoutError,
        UnknownCodeSystemError,
        UnknownContextKeyError,
        UnknownDomainError,
        UnknownGroupSourceError,
        UnknownOutputError,
    )
    from resolvekit.core.errors_base import (
        ExplainNotAvailableError,
        ResolvekitWarning,
        ResolverClosedError,
        ResolverError,
    )
    from resolvekit.core.model import (
        BulkResult,
        EntityRecord,
        ResolutionContext,
        ResolutionResult,
        ResolutionStatus,
    )
    from resolvekit.core.parse import DroppedSpan as DroppedSpan
    from resolvekit.core.parse import ParsedEntity as ParsedEntity
    from resolvekit.core.parse import ParseResult as ParseResult
    from resolvekit.core.util.sentinel import SentinelBlocklist as SentinelBlocklist

    resolve = default().resolve
    snap = default().snap
else:
    from resolvekit._convenience import resolve as resolve
    from resolvekit._convenience import snap as snap

    # Importing these loads pydantic and most of the package. The first call does
    # that anyway, so a program pays for it only when it resolves something.
    __getattr__, __dir__ = _lazy_exports(
        __name__,
        {
            "resolvekit._version": ["__version__"],
            "resolvekit.core.api.groups": ["Group", "GroupList", "Membership"],
            "resolvekit.core.api.resolver": ["Resolver"],
            "resolvekit.core.api.resolver_spec": ["ResolverSpec"],
            "resolvekit.core.byod.result": ["AugmentResult"],
            "resolvekit.core.catalogue.snapshot": ["Snapshot"],
            "resolvekit.core.errors": [
                "AmbiguousGroupError",
                "AmbiguousResolutionError",
                "CorrectionsError",
                "DataPackNotAvailableError",
                "DownloadError",
                "EntityNotFoundError",
                "GroupCoverageError",
                "GroupNotFoundError",
                "GroupTermsWarning",
                "NoModulesInstalledError",
                "OutputMissingError",
                "ResolutionError",
                "ResolutionTimeoutError",
                "UnknownCodeSystemError",
                "UnknownContextKeyError",
                "UnknownDomainError",
                "UnknownGroupSourceError",
                "UnknownOutputError",
            ],
            "resolvekit.core.errors_base": [
                "ExplainNotAvailableError",
                "ResolverClosedError",
                "ResolverError",
                "ResolvekitWarning",
            ],
            "resolvekit.core.model": [
                "BulkResult",
                "EntityRecord",
                "ResolutionContext",
                "ResolutionResult",
                "ResolutionStatus",
            ],
            "resolvekit.core.parse.result": [
                "DroppedSpan",
                "ParseResult",
                "ParsedEntity",
            ],
            "resolvekit.core.util.sentinel": ["SentinelBlocklist"],
        },
        submodules=["capabilities", "catalogues", "core", "shared", "specs"],
        before=_load_core,
        removed={
            "Crosswalk": "resolvekit.capabilities.Corrections",
            "CrosswalkError": "resolvekit.CorrectionsError",
            "IGNORE": "resolvekit.capabilities.Reject()",
        },
    )

__all__ = [
    "AmbiguousGroupError",
    "AmbiguousResolutionError",
    "AugmentResult",
    "BulkResult",
    "CorrectionsError",
    "DataPackNotAvailableError",
    "DownloadError",
    "DroppedSpan",
    "EntityNotFoundError",
    "EntityRecord",
    "ExplainNotAvailableError",
    "Group",
    "GroupCoverageError",
    "GroupList",
    "GroupNotFoundError",
    "GroupTermsWarning",
    "Membership",
    "NoModulesInstalledError",
    "OutputMissingError",
    "ParseResult",
    "ParsedEntity",
    "ResolutionContext",
    "ResolutionError",
    "ResolutionResult",
    "ResolutionStatus",
    "ResolutionTimeoutError",
    "ResolvekitWarning",
    "Resolver",
    "ResolverClosedError",
    "ResolverError",
    "ResolverSpec",
    "Snapshot",
    "UnknownCodeSystemError",
    "UnknownContextKeyError",
    "UnknownDomainError",
    "UnknownGroupSourceError",
    "UnknownOutputError",
    "bulk",
    "catalogues",
    "configure",
    "download",
    "entity",
    "group",
    "group_of",
    "groups",
    "modules",
    "override",
    "parse",
    "parse_bulk",
    "resolve",
    "resolve_id",
    "snap",
    "suggest",
    "to",
    "warm",
]
