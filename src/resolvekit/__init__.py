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
import sys
from typing import TYPE_CHECKING

from resolvekit._lazy import PUBLIC_MODULES as _PUBLIC_MODULES
from resolvekit._lazy import lazy_exports as _lazy_exports
from resolvekit._lazy import load_core as _load_core

__path__ = pkgutil.extend_path(__path__, __name__)

from resolvekit._convenience import (
    bulk,
    configure,
    download,
    entities,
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
    from resolvekit._core.api import Resolver, ResolverSpec
    from resolvekit._core.api.groups import Group, GroupList, Membership
    from resolvekit._core.byod.result import AugmentResult
    from resolvekit._core.catalogue import Snapshot
    from resolvekit._core.errors import (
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
    from resolvekit._core.errors_base import (
        ExplainNotAvailableError,
        ResolvekitWarning,
        ResolverClosedError,
        ResolverError,
    )
    from resolvekit._core.model import (
        BulkResult,
        EntityRecord,
        ResolutionContext,
        ResolutionResult,
        ResolutionStatus,
    )
    from resolvekit._core.parse import DroppedSpan as DroppedSpan
    from resolvekit._core.parse import ParsedEntity as ParsedEntity
    from resolvekit._core.parse import ParseResult as ParseResult
    from resolvekit._core.util.sentinel import SentinelBlocklist as SentinelBlocklist
    from resolvekit._version import __version__ as __version__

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
            "resolvekit._core.api.groups": ["Group", "GroupList", "Membership"],
            "resolvekit._core.api.resolver": ["Resolver"],
            "resolvekit._core.api.resolver_spec": ["ResolverSpec"],
            "resolvekit._core.byod.result": ["AugmentResult"],
            "resolvekit._core.catalogue.snapshot": ["Snapshot"],
            "resolvekit._core.errors": [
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
            "resolvekit._core.errors_base": [
                "ExplainNotAvailableError",
                "ResolverClosedError",
                "ResolverError",
                "ResolvekitWarning",
            ],
            "resolvekit._core.model": [
                "BulkResult",
                "EntityRecord",
                "ResolutionContext",
                "ResolutionResult",
                "ResolutionStatus",
            ],
            "resolvekit._core.parse.result": [
                "DroppedSpan",
                "ParseResult",
                "ParsedEntity",
            ],
            "resolvekit._core.util.sentinel": ["SentinelBlocklist"],
        },
        submodules=["capabilities", "catalogues", "specs"],
        before=_load_core,
        removed={
            "Crosswalk": "resolvekit.capabilities.Corrections",
            "CrosswalkError": "resolvekit.CorrectionsError",
            "IGNORE": "resolvekit.capabilities.Reject()",
            "core": _PUBLIC_MODULES,
            "extensions": _PUBLIC_MODULES,
            "packs": _PUBLIC_MODULES,
            "shared": _PUBLIC_MODULES,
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
    "entities",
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

# Importing pandas or Polars here would slow down every program that uses neither. A
# module without ``api`` is a stub, or is still loading.
if hasattr(sys.modules.get("pandas"), "api"):
    from resolvekit._pandas_integration import register as _register_pandas

    _register_pandas()
if hasattr(sys.modules.get("polars"), "api"):
    from resolvekit._polars_integration import register as _register_polars

    _register_polars()
