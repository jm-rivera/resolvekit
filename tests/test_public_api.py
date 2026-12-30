"""Freeze the public __all__ for all published modules.

If a name is added or removed, update the tuple here and bump the API changelog.
Tests intentionally fail loudly on drift.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
from collections.abc import Callable, Collection, Iterator
from datetime import date
from typing import Any, Literal, get_type_hints

import pytest

import resolvekit
from resolvekit import _convenience
from resolvekit._core.api import policies
from resolvekit._core.api import resolver as resolver_module
from resolvekit._core.api.groups import Group, GroupList
from resolvekit._core.api.output_view import OutputView
from resolvekit._core.api.query.match_policy import MinTier, TypePreference
from resolvekit._core.model import EntityRecord, ResolutionContext
from resolvekit._core.model.result import SuggestionResult
from resolvekit._core.parse.result import ParseResult
from resolvekit._core.util.lookup_input import _LookupText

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
    ),
    "resolvekit.types": (
        "BulkResult",
        "CacheInfo",
        "CandidateEvidenceSummary",
        "CandidateScorecard",
        "CandidateSummary",
        "CodeRecord",
        "EntityRecord",
        "EventType",
        "Group",
        "GroupList",
        "InspectMatch",
        "InspectionReport",
        "LoggingTraceSink",
        "MatchClass",
        "MatchTier",
        "Membership",
        "ModuleInfo",
        "NameRecord",
        "NormalizationProfile",
        "NormalizedText",
        "OutputView",
        "PipelineTiming",
        "ReasonCode",
        "RecordProblem",
        "RelationRecord",
        "ResolutionContext",
        "ResolutionResult",
        "ResolutionStatus",
        "ResolutionSummary",
        "ResolverInfo",
        "SQLiteTuning",
        "Scorecard",
        "SuggestionResult",
        "TextNormalizer",
        "TraceEvent",
        "TraceSink",
        "Verbosity",
    ),
    "resolvekit.capabilities": (
        "Candidate",
        "Capability",
        "CapabilityProfile",
        "Catalogue",
        "Corrections",
        "DefaultMatching",
        "DomainProfile",
        "ExactMatching",
        "Fail",
        "Feature",
        "ForDomain",
        "FullTextSearch",
        "FuzzyMatching",
        "Match",
        "PreferTypes",
        "Question",
        "Reject",
        "ResolverProfile",
        "ResolverSettings",
    ),
    "resolvekit.catalogues": (
        "china_statistical_areas_2023",
        "development_finance",
    ),
    "resolvekit.specs": (
        "Column",
        "Datapacks",
        "EntityType",
        "Modules",
        "Overlay",
        "RecordSource",
    ),
    "resolvekit.errors": (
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
    assert len(resolvekit.__all__) == 55


def test_resolvekit_all_excludes_removed_names() -> None:
    assert "translate" not in resolvekit.__all__
    assert "default" not in resolvekit.__all__


@pytest.mark.parametrize("name", ["types", "capabilities", "catalogues", "specs"])
def test_stable_module_all(name: str) -> None:
    assert _all(f"resolvekit.{name}") == _EXPECTED[f"resolvekit.{name}"]


def test_help_names_no_private_path() -> None:
    documented = {
        f"{module}.{name}": getattr(importlib.import_module(module), name)
        for module in ("resolvekit", *(m for m in _EXPECTED if "builder" not in m))
        for name in _all(module)
    }
    for path, value in list(documented.items()):
        if isinstance(value, type):
            documented |= {
                f"{path}.{name}": member
                for name, member in vars(value).items()
                if name == "__init__" or not name.startswith("_")
            }
    private = [
        path
        for path, value in documented.items()
        if "resolvekit._" in (inspect.getdoc(value) or "")
    ]
    assert documented and not private


def test_resolvekit_errors_all() -> None:
    assert _all("resolvekit.errors") == _EXPECTED["resolvekit.errors"]


@_requires_calibration
def test_resolvekit_builder_all() -> None:
    assert _all("resolvekit.builder") == _EXPECTED["resolvekit.builder"]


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

_OWN_RESOLVER = "an accessor has no resolver of its own"
_FIRST_ARGUMENT = "the accessor is on the column or its frame"
_BATCH_POLICY = "a policy for the rows of a batch"
_BOUND_OUTPUT = "the view already holds the output"
_COLUMN = "the accessor supplies the column"

# (surface, option) -> why the surface leaves out or adds the option.
_INTENDED_OPTIONS = {
    ("OutputView.resolve", "to"): _BOUND_OUTPUT,
    ("OutputView.resolve", "include_entity"): "an output needs the entity",
    ("OutputView.bulk", "to"): _BOUND_OUTPUT,
    ("OutputView.snap", "to"): _BOUND_OUTPUT,
    ("Series.resolve", "values"): _COLUMN,
    ("Series.resolve", "resolver"): _OWN_RESOLVER,
    ("Expr.resolve", "values"): _COLUMN,
    ("DataFrame.add_columns", "values"): "it takes the name of the column",
    ("DataFrame.add_columns", "column"): "it takes the name of the column",
    ("DataFrame.add_columns", "resolver"): _OWN_RESOLVER,
    ("Expr.resolve", "resolver"): _OWN_RESOLVER,
    ("Resolver.resolve_id", "to"): "it always returns the entity ID",
    ("Resolver.resolve_id", "include_entity"): "it always returns the entity ID",
    ("Resolver.resolve_id", "on_ambiguous"): "it has no result to hold the status",
    ("Resolver.bulk", "text"): "it takes values",
    ("Resolver.bulk", "values"): "it takes values",
    ("Resolver.bulk", "include_entity"): "any output loads the entities",
    ("Resolver.bulk", "on_no_value"): _BATCH_POLICY,
    ("Resolver.bulk", "on_no_match"): _BATCH_POLICY,
    ("Resolver.bulk", "fill_value"): _BATCH_POLICY,
    ("Resolver.bulk", "on_error"): _BATCH_POLICY,
    ("Resolver.bulk", "on_ambiguous"): _BATCH_POLICY,
    ("Resolver.snap", "text"): "it takes a query",
    ("Resolver.snap", "query"): "it takes a query",
    ("Resolver.snap", "candidates"): "the choice that snap() is limited to",
    ("Resolver.snap", "max_distance"): "the acceptance rule of snap()",
    ("Resolver.snap", "include_entity"): "it returns a candidate, without a result",
    ("Resolver.snap", "from_system"): "it ranks names and codes together",
    ("Resolver.snap", "min_tier"): "max_distance sets what it accepts",
    ("Resolver.snap", "prefer_types"): "the candidates limit the answer",
}

# (surface, parameter, attribute) -> why it differs.
_INTENDED_DIFFERENCES = {
    ("resolvekit.resolve", "include_entity", "default"): (
        "the module function fills result.entity for interactive use"
    ),
    ("resolvekit.resolve", "text", "annotation"): (
        "the method states the accepted types in its overloads, so its "
        "implementation takes object"
    ),
    ("OutputView.bulk", "on_no_value", "default"): "it takes the policy of the view",
    ("Series.resolve", "to", "kind"): _FIRST_ARGUMENT,
    ("Expr.resolve", "to", "kind"): _FIRST_ARGUMENT,
    ("DataFrame.add_columns", "to", "kind"): _FIRST_ARGUMENT,
    ("DataFrame.add_columns", "to", "default"): "a column needs an output",
    ("Expr.resolve", "to", "default"): "an expression needs its output type",
}

# Names the signatures use that one of the two modules imports for typing only.
_ANNOTATION_NAMES = {
    "Any": Any,
    "Collection": Collection,
    "EntityRecord": EntityRecord,
    "Group": Group,
    "GroupList": GroupList,
    "Literal": Literal,
    "OnAmbiguous": policies.OnAmbiguous,
    "OnError": policies.OnError,
    "OnNoMatch": policies.OnNoMatch,
    "OnNoValue": policies.OnNoValue,
    "ViewOnNoValue": policies.ViewOnNoValue,
    "MinTier": MinTier,
    "OutputView": OutputView,
    "ParseResult": ParseResult,
    "ResolutionContext": ResolutionContext,
    "Resolver": resolvekit.Resolver,
    "_LookupText": _LookupText,
    "SuggestionResult": SuggestionResult,
    "TypePreference": TypePreference,
    "_OutputValue": resolver_module._OutputValue,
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


def _option_pairs() -> Iterator[tuple[str, Callable[..., Any], Callable[..., Any]]]:
    """Yield each surface with the method whose options it should have."""
    import pandas as pd
    import polars as pl

    import resolvekit.pandas
    import resolvekit.polars

    resolver = resolvekit.Resolver
    for name in _WRAPPERS:
        yield f"resolvekit.{name}", getattr(_convenience, name), getattr(resolver, name)
    for name in ("resolve_id", "bulk", "snap"):
        yield f"Resolver.{name}", getattr(resolver, name), resolver.resolve
    for name, method in inspect.getmembers(OutputView, inspect.isfunction):
        if not name.startswith("_"):
            yield f"OutputView.{name}", method, getattr(resolver, name)
    # An accessor works on a column, so its methods follow bulk().
    for kind in (pd.Series, pd.DataFrame, pl.Series, pl.DataFrame, pl.Expr):
        for name, method in inspect.getmembers(kind.resolvekit, inspect.isfunction):
            if not name.startswith("_"):
                yield f"{kind.__name__}.{name}", method, resolver.bulk


def test_every_surface_has_the_same_options() -> None:
    options = set()
    differences = set()
    for surface, function, reference in _option_pairs():
        ours = dict(inspect.signature(function).parameters)
        theirs = dict(inspect.signature(reference).parameters)
        ours.pop("self", None)
        theirs.pop("self")
        options |= {(surface, name) for name in ours.keys() ^ theirs.keys()}
        shared = [name for name in ours if name in theirs]
        for name in shared:
            if ours[name].default is not theirs[name].default and (
                ours[name].default != theirs[name].default
            ):
                differences.add((surface, name, "default"))
            if ours[name].kind is not theirs[name].kind:
                differences.add((surface, name, "kind"))
        if not surface.startswith("resolvekit."):
            continue
        assert list(ours) == list(theirs), surface
        our_types = get_type_hints(function, localns=_ANNOTATION_NAMES)
        their_types = get_type_hints(reference, localns=_ANNOTATION_NAMES)
        assert our_types.get("return") == their_types.get("return"), surface
        differences |= {
            (surface, name, "annotation")
            for name in shared
            if our_types.get(name) != their_types.get(name)
        }
    assert options == set(_INTENDED_OPTIONS)
    assert differences == set(_INTENDED_DIFFERENCES)
