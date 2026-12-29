"""Tool specification and registry.

``ToolSpec`` is the single source of truth for a tool's identity: name,
distribution package, and entity-type coverage. Each adapter class carries
``spec: ClassVar[ToolSpec]``. ``tool_registry()`` returns an explicit list of
all known adapter classes; add new adapters to that list.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from benchmarks.tools.protocol import ResolverAdapter


@dataclass(frozen=True)
class ToolSpec:
    """Identity and coverage of one benchmark adapter."""

    name: str
    distribution: str
    offline: bool
    entity_types: frozenset[str]
    # Compute ECE and Brier score. Leave False for a tool whose confidence is
    # fixed or absent.
    supports_calibration: bool = False


def tool_registry() -> dict[str, type[ResolverAdapter]]:
    """Return a mapping of tool name to adapter class, keyed by ``cls.spec.name``."""
    from benchmarks.tools.country_converter import CountryConverterAdapter
    from benchmarks.tools.countryguess import CountryguessAdapter
    from benchmarks.tools.data_commons import DataCommonsAdapter
    from benchmarks.tools.geonamescache import GeonamescacheAdapter
    from benchmarks.tools.hdx import HdxAdapter
    from benchmarks.tools.pycountry import PycountryAdapter
    from benchmarks.tools.rapidfuzz_dict import RapidfuzzDictAdapter
    from benchmarks.tools.resolvekit import ResolvekitAdapter, ResolvekitTypedAdapter

    # The adapter in benchmarks/tools/ror.py is left out because no committed
    # dataset has ror/ IDs in expected_ids, so it cannot score. Add it when one does.
    classes: list[type[ResolverAdapter]] = [
        ResolvekitAdapter,
        ResolvekitTypedAdapter,
        PycountryAdapter,
        CountryConverterAdapter,
        CountryguessAdapter,
        HdxAdapter,
        GeonamescacheAdapter,
        RapidfuzzDictAdapter,
        DataCommonsAdapter,
    ]
    return {cls.spec.name: cls for cls in classes}
