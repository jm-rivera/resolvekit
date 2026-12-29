"""Public exceptions.

The exception and warning classes that the resolver, its data packs and the
module-level functions raise are re-exported here. Catch from this namespace to
stay independent of internal paths. Import the errors of evaluation, such as
``EvaluationError``, from ``resolvekit.evals``. The errors of the data build tools
stay in ``resolvekit.builder``, and ``NormalizationError`` in ``resolvekit.core.util``.

Example::

    from resolvekit.errors import AmbiguousResolutionError, DataPackNotAvailableError
"""

from typing import TYPE_CHECKING

from resolvekit.core.errors import (
    AmbiguousGroupError,
    AmbiguousLinkError,
    AmbiguousResolutionError,
    CorrectionsError,
    DataModuleNotFoundError,
    DataPackError,
    DataPackNormalizerVersionError,
    DataPackNotAvailableError,
    DataPackRuntimeVersionError,
    DownloadError,
    EntityNotFoundError,
    GroupCoverageError,
    GroupNotFoundError,
    GroupTermsWarning,
    IncompatibleFeatureSchemaError,
    IncompatibleVersionError,
    InvalidKeyError,
    LinkError,
    MissingModuleDependencyError,
    ModuleConflictError,
    ModuleRegistryError,
    NoModulesInstalledError,
    OutputMissingError,
    OverlayConstraintError,
    RecordsError,
    RegistryError,
    ResolutionError,
    ResolutionTimeoutError,
    UnknownCodeSystemError,
    UnknownContextKeyError,
    UnknownDomainError,
    UnknownGroupSourceError,
    UnknownOutputError,
    UnsupportedStoreError,
)
from resolvekit.core.errors_base import (
    BundleError,
    CapabilityBindingError,
    EnvironmentVariableError,
    ExplainNotAvailableError,
    FingerprintError,
    ResolvekitWarning,
    ResolverClosedError,
    ResolverError,
)

if not TYPE_CHECKING:
    # Hidden from type checkers, which would accept every name because of it.
    def __getattr__(name: str) -> object:
        if name == "CrosswalkError":
            # ``from resolvekit.errors import`` hides the text of an AttributeError.
            raise ImportError(
                "resolvekit.errors.CrosswalkError is removed; use CorrectionsError"
            )
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AmbiguousGroupError",
    "AmbiguousLinkError",
    "AmbiguousResolutionError",
    "BundleError",
    "CapabilityBindingError",
    "CorrectionsError",
    "DataModuleNotFoundError",
    "DataPackError",
    "DataPackNormalizerVersionError",
    "DataPackNotAvailableError",
    "DataPackRuntimeVersionError",
    "DownloadError",
    "EntityNotFoundError",
    "EnvironmentVariableError",
    "ExplainNotAvailableError",
    "FingerprintError",
    "GroupCoverageError",
    "GroupNotFoundError",
    "GroupTermsWarning",
    "IncompatibleFeatureSchemaError",
    "IncompatibleVersionError",
    "InvalidKeyError",
    "LinkError",
    "MissingModuleDependencyError",
    "ModuleConflictError",
    "ModuleRegistryError",
    "NoModulesInstalledError",
    "OutputMissingError",
    "OverlayConstraintError",
    "RecordsError",
    "RegistryError",
    "ResolutionError",
    "ResolutionTimeoutError",
    "ResolvekitWarning",
    "ResolverClosedError",
    "ResolverError",
    "UnknownCodeSystemError",
    "UnknownContextKeyError",
    "UnknownDomainError",
    "UnknownGroupSourceError",
    "UnknownOutputError",
    "UnsupportedStoreError",
]
