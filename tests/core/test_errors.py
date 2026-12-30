"""Tests for ResolveKit module and datapack error types."""

import copy
import importlib
import importlib.util
import pickle
from collections.abc import Callable
from datetime import date

import pytest

from resolvekit._core import (
    AmbiguousLinkError,
    AmbiguousResolutionError,
    DataModuleNotFoundError,
    DataPackError,
    IncompatibleVersionError,
    InvalidKeyError,
    LinkError,
    MissingModuleDependencyError,
    ModuleConflictError,
    NoModulesInstalledError,
    RegistryError,
    ResolutionError,
    UnknownDomainError,
    UnsupportedStoreError,
)
from resolvekit._core.errors_base import ResolverError
from resolvekit._core.model import CandidateSummary, ResolutionStatus
from resolvekit.types import RecordProblem

_ERROR_MODULES = ["resolvekit.errors", "resolvekit.evals"]
if all(importlib.util.find_spec(name) for name in ("numpy", "pandas")):
    _ERROR_MODULES.append("resolvekit.builder.pipeline")

_PUBLIC_ERRORS: list[type[ResolverError]] = [
    value
    for module in map(importlib.import_module, _ERROR_MODULES)
    for name in module.__all__
    if isinstance(value := getattr(module, name), type)
    and issubclass(value, Exception)
    and not issubclass(value, Warning)
]


class _CustomError(ResolverError, KeyError):
    """An error that a user of the package defines."""

    code = "custom"

    def __init__(self, *, key: str) -> None:
        self.key = key
        super().__init__(f"no entry for {key}", hint="add the entry")


_CANDIDATES = [CandidateSummary(entity_id="country/USA", score=0.9)]

# Classes that are not listed take a message and a hint.
_EXAMPLES: dict[str, Callable[[type], ResolverError]] = {
    "AmbiguousGroupError": lambda cls: cls(
        "EU", choices=[("groups/EU", "EU", "Members")], calls=["group('groups/EU')"]
    ),
    "GroupCoverageError": lambda cls: cls(
        "LDC", publisher="UN", as_of=date(1950, 1, 1), history_from=date(1971, 11, 18)
    ),
    "UnknownGroupSourceError": lambda cls: cls("UNN", available=["UN"]),
    "AmbiguousLinkError": lambda cls: cls({"iso3": "USA"}, ("a/1", "a/2"), "iso3"),
    "AmbiguousResolutionError": lambda cls: cls(_CANDIDATES),
    "CorrectionsError": lambda cls: cls(["country/XXX"], lines=["row 2"]),
    "DataModuleNotFoundError": lambda cls: cls("geo.cities", ["geo.countries"]),
    "DataPackNormalizerVersionError": lambda cls: cls(
        expected="2", found="1", module_id="geo.countries"
    ),
    "DataPackNotAvailableError": lambda cls: cls(
        ["geo.cities"], 12.0, other_release_module_ids=["geo.cities"]
    ),
    "DataPackRuntimeVersionError": lambda cls: cls(
        required_version="2.0", installed_version="1.0", module_id="geo.countries"
    ),
    "DownloadError": lambda cls: cls(
        module_id="geo.cities", url="https://example.com/cities.gz", reason="404"
    ),
    "EnvironmentVariableError": lambda cls: cls(
        "RESOLVEKIT_OFFLINE", "maybe", accepted=["1", "0"]
    ),
    "ExplainNotAvailableError": lambda cls: cls(hint="try this"),
    "IncompatibleFeatureSchemaError": lambda cls: cls(
        pack_id="geo", datapack_version="1", extractor_version="2"
    ),
    "IncompatibleVersionError": lambda cls: cls(
        module_id="geo.countries",
        field="entity_schema_version",
        found="2.0",
        supported="1.0",
    ),
    "RecordsError": lambda cls: cls(
        [RecordProblem(3, "sku", "missing_id", "no ID")], table="companies"
    ),
    "InvalidKeyError": lambda cls: cls("iso3", "?", "bad key"),
    "MissingModuleDependencyError": lambda cls: cls("geo.cities", ["geo.admin1"]),
    "ModuleConflictError": lambda cls: cls(
        domain="geo",
        left_module_id="a",
        right_module_id="b",
        overlapping_entity_ids=["country/FRA"],
    ),
    "NoModulesInstalledError": lambda cls: cls(),
    "OutputMissingError": lambda cls: cls(
        entity_id="country/USA", requested="dac", available_codes=["iso3"]
    ),
    "ResolutionError": lambda cls: cls(
        ResolutionStatus.NO_MATCH, _CANDIDATES, "no match", hint="try this"
    ),
    "UnknownCodeSystemError": lambda cls: cls("ISO3", ["iso3"]),
    "UnknownContextKeyError": lambda cls: cls(["region"], ["country"]),
    "UnknownDomainError": lambda cls: cls(["goe"], ["geo"]),
    "UnknownOutputError": lambda cls: cls("ISO3", ["iso3"]),
    "UnsupportedStoreError": lambda cls: cls("postgres"),
    "_CustomError": lambda cls: cls(key="iso3"),
}


@pytest.mark.parametrize("error_type", [*_PUBLIC_ERRORS, _CustomError])
def test_error_contract(error_type: type[ResolverError]) -> None:
    """Every public error is a ResolverError with its own code and can be copied."""
    assert issubclass(error_type, ResolverError)
    others = [cls for cls in _PUBLIC_ERRORS if cls is not error_type]
    assert error_type.code not in [cls.code for cls in others]

    example = _EXAMPLES.get(
        error_type.__name__, lambda cls: cls("message", hint="try this")
    )
    error = example(error_type)
    notes = getattr(error, "__notes__", [])
    assert notes == ([f"Hint: {error.hint}"] if error.hint else [])
    for copied in (
        pickle.loads(pickle.dumps(error)),
        copy.copy(error),
        copy.deepcopy(error),
    ):
        assert type(copied) is error_type
        assert str(copied) == str(error)
        assert vars(copied) == vars(error)


def test_base_error_is_exception() -> None:
    assert issubclass(DataPackError, Exception)
    assert str(DataPackError("test message")) == "test message"


def test_missing_module_dependency_error() -> None:
    error = MissingModuleDependencyError("geo.cities", ["geo.admin1", "geo.countries"])
    assert error.module_id == "geo.cities"
    assert error.missing_module_ids == ["geo.admin1", "geo.countries"]
    assert "geo.cities" in str(error)
    assert "geo.admin1" in str(error)


def test_module_not_found_error_lists_available_modules() -> None:
    error = DataModuleNotFoundError("geo.cities", ["geo.countries"])
    assert error.module_id == "geo.cities"
    assert error.searched == ["geo.countries"]
    assert "geo.cities" in str(error)
    assert "geo.countries" in str(error)


def test_no_modules_installed_error() -> None:
    error = NoModulesInstalledError()
    assert isinstance(error, DataPackError)
    assert error.hint is not None
    assert "pip install" in error.hint
    assert "resolvekit[geo]" in error.hint


def test_module_conflict_error_captures_overlap() -> None:
    error = ModuleConflictError(
        domain="geo",
        left_module_id="geo.countries",
        right_module_id="geo.cities",
        overlapping_entity_ids=["country/FRA"],
    )
    assert error.domain == "geo"
    assert error.left_module_id == "geo.countries"
    assert error.right_module_id == "geo.cities"
    assert error.overlapping_entity_ids == ["country/FRA"]


def test_link_errors_are_typed() -> None:
    assert issubclass(LinkError, DataPackError)
    assert issubclass(AmbiguousLinkError, LinkError)
    assert issubclass(InvalidKeyError, LinkError)


def test_ambiguous_link_error_message_contains_context() -> None:
    error = AmbiguousLinkError(
        overlay_row={"iso3": "USA"},
        candidates=("geo/USA", "geo/USA-historical"),
        link_key="iso3",
    )
    assert "geo/USA" in str(error)
    assert "iso3" in str(error)


def test_incompatible_version_error_stores_versions() -> None:
    error = IncompatibleVersionError(
        module_id="geo.countries",
        field="entity_schema_version",
        found="2.0",
        supported="1.0",
    )
    assert error.module_id == "geo.countries"
    assert error.found == "2.0"
    assert error.supported == "1.0"
    assert error.field == "entity_schema_version"


def test_unsupported_store_and_registry_errors() -> None:
    assert issubclass(UnsupportedStoreError, DataPackError)
    assert issubclass(RegistryError, DataPackError)
    assert "postgres" in str(UnsupportedStoreError("postgres"))
    assert "geo.countries" in str(RegistryError("geo.countries"))


def test_resolution_error() -> None:
    error = ResolutionError(status=ResolutionStatus.NO_MATCH)
    assert error.status == ResolutionStatus.NO_MATCH
    assert error.candidates == []
    assert "no_match" in str(error)


def test_ambiguous_resolution_error() -> None:
    candidates = [
        CandidateSummary(entity_id="country/USA", score=0.9),
        CandidateSummary(entity_id="org/USA", score=0.85),
    ]
    error = AmbiguousResolutionError(candidates=candidates)
    assert isinstance(error, ResolutionError)
    assert error.status == ResolutionStatus.AMBIGUOUS
    assert len(error.candidates) == 2
    assert "2 candidates" in str(error)


def test_unknown_domain_error_with_suggestion() -> None:
    error = UnknownDomainError(["goe"], ["geo", "org"])
    assert isinstance(error, ValueError)
    assert error.unknown == ["goe"]
    assert error.available == ["geo", "org"]
    assert error.hint is not None
    assert "did you mean" in error.hint
    assert "geo" in error.hint


def test_unknown_domain_error_without_suggestion() -> None:
    error = UnknownDomainError(["xyz"], ["geo", "org"])
    assert "'xyz'" in str(error)
