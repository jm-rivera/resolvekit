"""Tests for Resolver.resolve(to=) and the other single-value lookups."""

from __future__ import annotations

from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import polars as pl
import pytest

from resolvekit._core.api.resolver import Resolver
from resolvekit._core.model.entity import CodeRecord, EntityRecord
from resolvekit._core.model.result import (
    CandidateSummary,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)


def _make_entity(
    entity_id: str = "country/USA",
    iso2: str = "US",
    iso3: str = "USA",
) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name="United States",
        canonical_name_norm="united states",
        codes=[
            CodeRecord(system="iso3", value=iso3, value_norm=iso3.lower()),
            CodeRecord(system="iso2", value=iso2, value_norm=iso2.lower()),
        ],
    )


def _resolved_result(entity: EntityRecord) -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id=entity.entity_id,
        entity=entity,
        reasons=[ReasonCode.EXACT_NAME_MATCH],
    )


def _make_resolver_with_result(result: ResolutionResult) -> Resolver:
    runner = MagicMock()
    runner.available_packs = frozenset({"geo"})
    resolver = Resolver(runner=runner, cache_size=0)
    resolver._resolve_flow.resolve_row = MagicMock(return_value=result)  # type: ignore[method-assign]
    return resolver


def test_resolve_to_iso3_returns_string() -> None:
    entity = _make_entity()
    result = _resolved_result(entity)
    resolver = _make_resolver_with_result(result)
    value = resolver.resolve("United States", to="iso3")
    assert value == "USA"


def test_resolve_to_iso2_returns_string() -> None:
    entity = _make_entity()
    result = _resolved_result(entity)
    resolver = _make_resolver_with_result(result)
    value = resolver.resolve("United States", to="iso2")
    assert value == "US"


def test_resolve_to_none_returns_result_object() -> None:
    entity = _make_entity()
    result = _resolved_result(entity)
    resolver = _make_resolver_with_result(result)
    value = resolver.resolve("United States")
    assert isinstance(value, ResolutionResult)


def test_resolve_to_iso3_no_match_returns_none() -> None:
    no_match = ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        reasons=[ReasonCode.NO_CANDIDATES],
    )
    resolver = _make_resolver_with_result(no_match)
    assert resolver.resolve("Atlantis", to="iso3") is None


@pytest.mark.parametrize(
    "values", [["US"], pd.Series(["US"]), pl.Series(["US"]), np.array(["US"])]
)
def test_resolve_with_many_values_raises_typeerror_with_hint(values: object) -> None:
    runner = MagicMock()
    runner.available_packs = frozenset({"geo"})
    resolver = Resolver(runner=runner, cache_size=0)
    with pytest.raises(TypeError) as exc_info:
        resolver.resolve(values)  # type: ignore[call-overload]
    err = exc_info.value
    assert hasattr(err, "hint")
    assert "bulk" in err.hint  # type: ignore[attr-defined]


def test_resolve_to_iso3_ambiguous_raises() -> None:
    from resolvekit._core.errors import AmbiguousResolutionError

    ambiguous = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        candidates=[
            CandidateSummary(entity_id="country/EU"),
            CandidateSummary(entity_id="org/EU"),
        ],
        reasons=[ReasonCode.AMBIGUOUS_DOMAIN_COLLISION],
    )
    resolver = _make_resolver_with_result(ambiguous)
    with pytest.raises(AmbiguousResolutionError):
        resolver.resolve("EU", to="iso3")


def test_resolve_code_input_auto_detect_iso2_to_iso3() -> None:
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        assert resolver.resolve("US", to=None).entity_id == "country/USA"
        assert resolver.resolve("US", to="iso3") == "USA"


def test_resolver_get_entity_removed() -> None:
    runner = MagicMock()
    resolver = Resolver(runner=runner, cache_size=0)
    assert not hasattr(resolver, "get_entity"), (
        "get_entity should be removed; use resolver.entity() instead"
    )


def test_resolver_translate_removed() -> None:
    runner = MagicMock()
    resolver = Resolver(runner=runner, cache_size=0)
    assert not hasattr(resolver, "translate"), (
        "translate should be removed; use resolve(text, to=...) instead"
    )


def test_resolver_resolve_many_removed() -> None:
    runner = MagicMock()
    resolver = Resolver(runner=runner, cache_size=0)
    public_methods = {name for name in dir(resolver) if not name.startswith("_")}
    assert "resolve_many" not in public_methods, (
        "resolve_many should be removed; use resolver.bulk() instead"
    )


@pytest.mark.parametrize(
    ("name", "advice"),
    [
        ("available_packs", "domains"),
        ("data_version_summary", "info.data_version"),
        ("pack_normalizers", "no replacement"),
        ("resolve_detailed", "resolve()"),
        ("resolve_explained", "resolve(...).explain()"),
        ("store_for", "no replacement"),
        ("store_for_domain", "no replacement"),
    ],
)
def test_internal_names_are_removed_with_advice(name: str, advice: str) -> None:
    resolver = Resolver(runner=MagicMock(), cache_size=0)
    assert not hasattr(resolver, name)
    assert name not in dir(resolver)
    with pytest.raises(AttributeError) as caught:
        getattr(resolver, name)
    assert advice in str(caught.value)


def test_a_subclass_property_with_a_removed_name_keeps_its_own_error() -> None:
    class Local(Resolver):
        @property
        def available_packs(self) -> object:
            return self._runner.missing

    with pytest.raises(AttributeError, match="missing"):
        _ = Local(runner=MagicMock(spec=["close"]), cache_size=0).available_packs


def test_resolver_resolve_series_removed() -> None:
    runner = MagicMock()
    resolver = Resolver(runner=runner, cache_size=0)
    assert not hasattr(resolver, "resolve_series"), (
        "resolve_series should be removed; use resolver.bulk() instead"
    )


def test_resolver_resolve_series_explained_removed() -> None:
    runner = MagicMock()
    resolver = Resolver(runner=runner, cache_size=0)
    assert not hasattr(resolver, "resolve_series_explained"), (
        "resolve_series_explained should be removed; use bulk(output='frame') instead"
    )


def test_resolve_id_on_ambiguous_null_returns_none() -> None:
    ambiguous = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        candidates=[CandidateSummary(entity_id="country/EU")],
        reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
    )
    resolver = _make_resolver_with_result(ambiguous)
    result = resolver.resolve_id("EU", on_ambiguous="null")
    assert result is None


def test_resolve_id_on_ambiguous_best_returns_top_entity_id() -> None:
    ambiguous = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        candidates=[
            CandidateSummary(entity_id="country/EU", score=0.9),
            CandidateSummary(entity_id="org/EU", score=0.7),
        ],
        reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
    )
    resolver = _make_resolver_with_result(ambiguous)
    result = resolver.resolve_id("EU", on_ambiguous="best")
    assert result == "country/EU"


def test_resolve_id_on_ambiguous_raise_default() -> None:
    from resolvekit._core.errors import AmbiguousResolutionError

    ambiguous = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        candidates=[CandidateSummary(entity_id="country/EU")],
        reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
    )
    resolver = _make_resolver_with_result(ambiguous)
    with pytest.raises(AmbiguousResolutionError):
        resolver.resolve_id("EU")
