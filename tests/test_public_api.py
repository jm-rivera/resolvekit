"""Freeze the public __all__ for all published modules.

If a name is added or removed, update the tuple here and bump the API changelog.
Tests intentionally fail loudly on drift.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
from collections.abc import Collection
from datetime import date
from typing import Any, Literal, get_type_hints

import pytest

import resolvekit
from resolvekit import _convenience
from resolvekit.core.api import resolver as resolver_module
from resolvekit.core.api.groups import Group, GroupList
from resolvekit.core.api.output_view import OutputView
from resolvekit.core.api.query.match_policy import MinTier, TypePreference
from resolvekit.core.model import EntityRecord, ResolutionContext
from resolvekit.core.model.crosswalk import Crosswalk
from resolvekit.core.parse.result import ParseResult
from resolvekit.core.util.lookup_input import _LookupText

_requires_calibration = pytest.mark.skipif(
    any(importlib.util.find_spec(dep) is None for dep in ("numpy", "pandas")),
    reason="requires NumPy and pandas from the calibration extra",
)


def _all(module_name: str) -> tuple[str, ...]:
    return tuple(sorted(importlib.import_module(module_name).__all__))


_EXPECTED: dict[str, tuple[str, ...]] = {
    "resolvekit": (
        "AmbiguousGroupError",
        "AmbiguousResolutionError",
        "AugmentResult",
        "BulkResult",
        "Crosswalk",
        "CrosswalkError",
        "DataPackNotAvailableError",
        "DroppedSpan",
        "EntityNotFoundError",
        "EntityRecord",
        "ExplainNotAvailableError",
        "Group",
        "GroupCoverageError",
        "GroupList",
        "GroupNotFoundError",
        "GroupTermsWarning",
        "IGNORE",
        "Membership",
        "NoModulesInstalledError",
        "OutputMissingError",
        "ParseResult",
        "ParsedEntity",
        "ResolutionContext",
        "ResolutionError",
        "ResolutionResult",
        "ResolutionStatus",
        "Resolver",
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
    ),
    "resolvekit.types": (
        "BulkResult",
        "CacheInfo",
        "CandidateSummary",
        "EntityRecord",
        "Group",
        "GroupList",
        "InspectMatch",
        "InspectionReport",
        "LoggingTraceSink",
        "MatchTier",
        "Membership",
        "ModuleInfo",
        "ReasonCode",
        "RefinementHint",
        "ResolutionContext",
        "ResolutionResult",
        "ResolutionStatus",
        "ResolverInfo",
        "RoutingMode",
        "SQLiteTuning",
        "Scorecard",
        "Verbosity",
    ),
    "resolvekit.errors": (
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
    ),
    "resolvekit.diagnostics": (
        "inspect",
        "search",
    ),
    "resolvekit.core": (
        "AmbiguousLinkError",
        "AmbiguousResolutionError",
        "Candidate",
        "CandidateEvidence",
        "CandidateSummary",
        "ConstraintOutcome",
        "DataModuleNotFoundError",
        "DataPackError",
        "DataPackLoader",
        "DataPackMetadata",
        "DataPackNormalizerVersionError",
        "DataPackRuntimeVersionError",
        "DomainPack",
        "DomainRegistry",
        "EntityRecord",
        "EntityStore",
        "ExplainedResolution",
        "GenerationContext",
        "IncompatibleFeatureSchemaError",
        "IncompatibleVersionError",
        "InvalidKeyError",
        "LinkError",
        "LoadedDataPack",
        "MatchTier",
        "MissingModuleDependencyError",
        "ModuleConflictError",
        "ModuleRegistryError",
        "NoModulesInstalledError",
        "NormalizationProfile",
        "NormalizedText",
        "Query",
        "ReasonCode",
        "RefinementHint",
        "RegistryError",
        "ResolutionContext",
        "ResolutionError",
        "ResolutionResult",
        "ResolutionStatus",
        "RetrievalSummary",
        "SQLiteEntityStore",
        "ScoreSummary",
        "Severity",
        "TextNormalizer",
        "UnknownDomainError",
        "UnsupportedStoreError",
        "default_registry",
        "get_module_path",
        "get_pack_factory",
        "list_available_modules",
        "register_module",
        "register_pack_factory",
        "unregister_module",
    ),
    "resolvekit.builder": (
        "BuildOptions",
        "BuildOutcome",
        "BuildPlan",
        "BuildStatus",
        "DiscoveredEntityFacts",
        "DomainInspection",
        "EntityClassificationSummary",
        "EntityFilter",
        "InspectionOutcome",
        "ModuleRecipe",
        "QualityPolicy",
        "ReleaseRecord",
        "build",
        "inspect",
        "list_releases",
        "presets",
        "resume",
    ),
    "resolvekit.extensions": (
        "CandidateEvidence",
        "CandidateSource",
        "Constraint",
        "ConstraintRole",
        "EntityRecord",
        "EntityStore",
        "FeatureExtractor",
        "FeatureVector",
        "FeaturesV1",
        "GenerationContext",
        "MatchTier",
        "Scorer",
        "SourcePhase",
        "TraceSink",
    ),
    "resolvekit.builder.pipeline": (
        "ADAPTER_FACTORIES",
        "BuildContext",
        "BuildExecutionError",
        "ChunkWorkItem",
        "DomainArtifacts",
        "FEATURE_SCHEMA_BY_DOMAIN",
        "ReleaseCandidate",
        "STAGES",
        "build_adapter_registry",
        "build_inspection_adapter_registry",
        "execute_build",
        "run_stage",
        "validate_packaged_artifacts",
        "write_build_report",
    ),
    "resolvekit.builder.sources": (
        "DataCommonsGeoSourceAdapter",
        "DataCommonsOrgSourceAdapter",
        "SourceAdapter",
    ),
    "resolvekit.builder.sqlite": (
        "REQUIRED_TABLES",
        "SCHEMA_SQL",
        "TABLE_DIFF_SPECS",
        "attached_db",
        "build_symspell_dictionary",
        "compute_selected_ids",
        "compute_table_diff",
        "connect_sqlite",
        "copy_subset_to_datapack",
        "count_entities",
        "count_missing_relation_targets",
        "ensure_sqlite_schema",
        "insert_normalized_payload",
        "list_missing_relation_targets",
        "quote_identifier",
        "rebuild_fts",
        "sample_keys",
        "staging_db_path",
        "table_count",
        "transaction",
        "validate_domain_db",
        "write_domain_diffs",
    ),
}


def test_resolvekit_all() -> None:
    assert _all("resolvekit") == _EXPECTED["resolvekit"]


def test_resolvekit_all_count() -> None:
    assert len(resolvekit.__all__) == 53


def test_resolvekit_all_excludes_removed_names() -> None:
    assert "translate" not in resolvekit.__all__
    assert "default" not in resolvekit.__all__


def test_resolvekit_types_all() -> None:
    assert _all("resolvekit.types") == _EXPECTED["resolvekit.types"]


def test_resolvekit_errors_all() -> None:
    assert _all("resolvekit.errors") == _EXPECTED["resolvekit.errors"]


def test_resolvekit_diagnostics_all() -> None:
    assert _all("resolvekit.diagnostics") == _EXPECTED["resolvekit.diagnostics"]


def test_resolvekit_core_all() -> None:
    assert _all("resolvekit.core") == _EXPECTED["resolvekit.core"]


@_requires_calibration
def test_resolvekit_builder_all() -> None:
    assert _all("resolvekit.builder") == _EXPECTED["resolvekit.builder"]


def test_resolvekit_extensions_all() -> None:
    assert _all("resolvekit.extensions") == _EXPECTED["resolvekit.extensions"]


@_requires_calibration
def test_resolvekit_builder_pipeline_all() -> None:
    assert (
        _all("resolvekit.builder.pipeline") == _EXPECTED["resolvekit.builder.pipeline"]
    )


@_requires_calibration
def test_resolvekit_builder_sources_all() -> None:
    assert _all("resolvekit.builder.sources") == _EXPECTED["resolvekit.builder.sources"]


@_requires_calibration
def test_resolvekit_builder_sqlite_all() -> None:
    assert _all("resolvekit.builder.sqlite") == _EXPECTED["resolvekit.builder.sqlite"]


_WRAPPERS = (
    "bulk",
    "entity",
    "group",
    "group_of",
    "groups",
    "parse",
    "parse_bulk",
    "resolve",
    "resolve_id",
    "snap",
    "suggest",
    "to",
    "warm",
)

# (function, parameter, attribute) -> why the module function differs.
_INTENDED_DIFFERENCES = {
    ("resolve", "include_entity", "default"): (
        "the module function fills result.entity for interactive use"
    ),
    ("resolve", "text", "annotation"): (
        "the method states the accepted types in its overloads, so its "
        "implementation takes object"
    ),
}

# Names the signatures use that one of the two modules imports for typing only.
_ANNOTATION_NAMES = {
    "Any": Any,
    "Collection": Collection,
    "Crosswalk": Crosswalk,
    "EntityRecord": EntityRecord,
    "Group": Group,
    "GroupList": GroupList,
    "Literal": Literal,
    "MinTier": MinTier,
    "OutputView": OutputView,
    "ParseResult": ParseResult,
    "ResolutionContext": ResolutionContext,
    "Resolver": resolvekit.Resolver,
    "_LookupText": _LookupText,
    "TypePreference": TypePreference,
    "_ResolveTarget": resolver_module._ResolveTarget,
    "_ResolveValue": resolver_module._ResolveValue,
    "date": date,
}


def test_every_module_wrapper_is_compared() -> None:
    wrappers = {
        name
        for name, value in vars(_convenience).items()
        if inspect.isfunction(value)
        and not name.startswith("_")
        and hasattr(resolvekit.Resolver, name)
    }
    assert wrappers == set(_WRAPPERS)


def test_module_functions_match_the_resolver_methods() -> None:
    differences = set()
    for name in _WRAPPERS:
        function = getattr(_convenience, name)
        method = getattr(resolvekit.Resolver, name)
        ours = dict(inspect.signature(function).parameters)
        theirs = dict(inspect.signature(method).parameters)
        del theirs["self"]
        assert list(ours) == list(theirs), name
        our_types = get_type_hints(function, localns=_ANNOTATION_NAMES)
        their_types = get_type_hints(method, localns=_ANNOTATION_NAMES)
        assert our_types.get("return") == their_types.get("return"), name
        for parameter, ours_p in ours.items():
            theirs_p = theirs[parameter]
            if ours_p.default is not theirs_p.default and (
                ours_p.default != theirs_p.default
            ):
                differences.add((name, parameter, "default"))
            if ours_p.kind is not theirs_p.kind:
                differences.add((name, parameter, "kind"))
            if our_types.get(parameter) != their_types.get(parameter):
                differences.add((name, parameter, "annotation"))
    assert differences == set(_INTENDED_DIFFERENCES)
