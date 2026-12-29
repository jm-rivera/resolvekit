"""Public exceptions.

Every exception class that resolvekit raises is re-exported here. Catch from
this namespace to stay independent of internal paths.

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
