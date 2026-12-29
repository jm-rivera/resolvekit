"""The built-in adapters declare their capabilities through the source protocols."""

from __future__ import annotations

import pytest

from resolvekit.builder.sources import (
    DataCommonsGeoSourceAdapter,
    DataCommonsOrgSourceAdapter,
)
from resolvekit.builder.sources.protocol import (
    FilteredDiscoveryAdapter,
    IncrementalFilteredDiscoveryAdapter,
    InspectableSourceAdapter,
)


@pytest.mark.parametrize(
    ("adapter_type", "incremental"),
    [(DataCommonsGeoSourceAdapter, True), (DataCommonsOrgSourceAdapter, False)],
)
def test_built_in_adapters_satisfy_the_capability_protocols(
    adapter_type, incremental: bool
) -> None:
    adapter = adapter_type()

    assert isinstance(adapter, FilteredDiscoveryAdapter)
    assert isinstance(adapter, InspectableSourceAdapter)
    assert isinstance(adapter, IncrementalFilteredDiscoveryAdapter) is incremental
