"""resolvekit.errors — public error exports.

All exception classes that resolvekit can raise are re-exported here.
Catch from this namespace for stable, version-proof exception handling.

Example::

    from resolvekit.errors import AmbiguousResolutionError, DataPackNotAvailableError
"""

from resolvekit.core.errors import (
    AmbiguousGroupError,
    AmbiguousLinkError,
    AmbiguousResolutionError,
    CrosswalkError,
    DataModuleNotFoundError,
    DataPackError,
    DataPackNormalizerVersionError,
    DataPackNotAvailableError,
    DataPackRuntimeVersionError,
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
    RegistryError,
    ResolutionError,
    UnknownCodeSystemError,
    UnknownContextKeyError,
    UnknownDomainError,
    UnknownGroupSourceError,
    UnknownOutputError,
    UnsupportedStoreError,
)
from resolvekit.core.errors_base import (
    BundleError,
    ExplainNotAvailableError,
    FingerprintError,
    ResolverError,
)

__all__ = [
    "AmbiguousGroupError",
    "AmbiguousLinkError",
    "AmbiguousResolutionError",
    "BundleError",
    "CrosswalkError",
    "DataModuleNotFoundError",
    "DataPackError",
    "DataPackNormalizerVersionError",
    "DataPackNotAvailableError",
    "DataPackRuntimeVersionError",
    "EntityNotFoundError",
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
    "RegistryError",
    "ResolutionError",
    "ResolverError",
    "UnknownCodeSystemError",
    "UnknownContextKeyError",
    "UnknownDomainError",
    "UnknownGroupSourceError",
    "UnknownOutputError",
    "UnsupportedStoreError",
]
