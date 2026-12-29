"""Tests for adapter capability flags, predicates and helpers."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from resolvekit.builder.sources.datacommons.adapter import (
    DataCommonsSourceAdapter,
    DomainAdapterConfig,
)
from resolvekit.builder.sources.datacommons.geo.adapter import (
    DataCommonsGeoSourceAdapter,
)
from resolvekit.builder.sources.datacommons.specs import DataCommonsDomainSpec
from resolvekit.builder.sources.protocol import (
    IncrementalFilteredDiscoveryAdapter,
    adapter_supports_filtered_discovery,
    adapter_supports_inspection,
)


def _make_spec(**overrides: bool) -> DataCommonsDomainSpec:
    defaults: dict = {
        "domain": "test",
        "profile": MagicMock(),
        "discover_entities": MagicMock(),
        "discover_entities_filtered": MagicMock(),
        "collect_discovered_entity_facts": MagicMock(),
    }
    defaults.update(overrides)
    return DataCommonsDomainSpec(**defaults)


def _make_adapter(spec: DataCommonsDomainSpec) -> DataCommonsSourceAdapter:
    config = DomainAdapterConfig(
        domain_spec=spec,
        dc_api_factory=MagicMock(return_value=MagicMock()),
        fetch_raw_chunk_fn=MagicMock(),
        filter_entities_fn=MagicMock(),
    )
    return DataCommonsSourceAdapter(config)


def test_default_spec_supports_filtered_discovery() -> None:
    spec = _make_spec()
    assert spec.supports_filtered_discovery is True


def test_default_spec_supports_inspection() -> None:
    spec = _make_spec()
    assert spec.supports_inspection is True


def test_adapter_supports_filtered_discovery_default_true() -> None:
    adapter = _make_adapter(_make_spec())
    assert adapter_supports_filtered_discovery(adapter) is True


def test_adapter_supports_inspection_default_true() -> None:
    adapter = _make_adapter(_make_spec())
    assert adapter_supports_inspection(adapter) is True


def test_spec_with_filtered_discovery_disabled() -> None:
    adapter = _make_adapter(_make_spec(supports_filtered_discovery=False))
    assert adapter.supports_filtered_discovery() is False
    assert adapter_supports_filtered_discovery(adapter) is False


def test_discover_entities_filtered_raises_when_disabled() -> None:
    adapter = _make_adapter(_make_spec(supports_filtered_discovery=False))
    with pytest.raises(NotImplementedError):
        adapter.discover_entities_filtered("test", ["SomeType"], False)


def test_spec_with_inspection_disabled() -> None:
    adapter = _make_adapter(_make_spec(supports_inspection=False))
    assert adapter.supports_inspection() is False
    assert adapter_supports_inspection(adapter) is False


def test_inspect_domain_raises_when_disabled() -> None:
    adapter = _make_adapter(_make_spec(supports_inspection=False))
    with pytest.raises(NotImplementedError):
        adapter.inspect_domain(
            "test",
            include_entity_types=["SomeType"],
            include_relation_targets=False,
        )


def test_structural_fallback_filtered_discovery_present() -> None:

    class LegacyAdapter:
        def discover_entities_filtered(self, *_a, **_kw): ...

    assert adapter_supports_filtered_discovery(LegacyAdapter()) is True


def test_structural_fallback_filtered_discovery_absent() -> None:

    class MinimalAdapter:
        pass

    assert adapter_supports_filtered_discovery(MinimalAdapter()) is False


def test_structural_fallback_inspection_present() -> None:

    class LegacyAdapter:
        def inspect_domain(self, *_a, **_kw): ...

    assert adapter_supports_inspection(LegacyAdapter()) is True


def test_structural_fallback_inspection_absent() -> None:

    class MinimalAdapter:
        pass

    assert adapter_supports_inspection(MinimalAdapter()) is False


def test_geo_adapter_satisfies_incremental_filtered_discovery() -> None:
    geo = DataCommonsGeoSourceAdapter()
    assert isinstance(geo, IncrementalFilteredDiscoveryAdapter)
