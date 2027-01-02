"""Tests for GenericPack (custom domain pack).

Module-scoped fixture registers GenericPack via factory registration.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from resolvekit._core.datapack import NORMALIZER_VERSION
from resolvekit._core.registry import register_pack_factory
from resolvekit._packs.custom import GenericPack
from resolvekit._packs.custom.normalizer import CustomNormalizer
from resolvekit._packs.custom.pack import CUSTOM_NORMALIZATION_PROFILE
from resolvekit._shared.build import BaseDataPackBuilder


@pytest.fixture(autouse=True, scope="module")
def _register_custom_pack() -> None:
    """Register GenericPack factory so Resolver.from_datapacks resolves custom."""
    register_pack_factory("custom", GenericPack)


def _write_custom_metadata(
    path: Path,
    *,
    datapack_id: str = "custom.test-v1",
    module_id: str = "custom.test",
) -> None:
    """Write a metadata.json that describes a custom base pack."""
    payload = {
        "datapack_id": datapack_id,
        "module_id": module_id,
        "domain_pack_id": "custom",
        "module_dependencies": [],
        "entity_schema_version": "1.0.0",
        "feature_schema_version": "custom.features.v1",
        "normalizer_version": NORMALIZER_VERSION,
        "build_timestamp": "2024-01-15T10:00:00Z",
        "pack_type": "base",
        "store_type": "sqlite",
        "store_file": "entities.sqlite",
    }
    (path / "metadata.json").write_text(json.dumps(payload, indent=2) + "\n")


def _build_custom_pack(tmp_path: Path) -> Path:
    """Build a small custom pack with two entities and return the pack dir."""
    pack_dir = tmp_path / "custom.test"
    pack_dir.mkdir()

    with BaseDataPackBuilder(output_dir=pack_dir) as builder:
        builder.create_database()

        # add_entity inserts the canonical name row itself.
        builder.add_entity(
            entity_id="custom/w1",
            entity_type="custom.item",
            canonical_name="Widget",
            canonical_name_norm="widget",
        )
        builder.add_code("custom/w1", "sku", "ABC", "abc")

        builder.add_entity(
            entity_id="custom/g1",
            entity_type="custom.item",
            canonical_name="Gadget",
            canonical_name_norm="gadget",
        )
        builder.add_code("custom/g1", "sku", "XYZ", "xyz")

        builder.finalize()

    _write_custom_metadata(pack_dir)
    return pack_dir


class TestGenericPackProtocol:
    def test_pack_id(self) -> None:
        pack = GenericPack()
        assert pack.pack_id == "custom"

    def test_applies_types_attributes_and_dates_of_the_context(self) -> None:
        keys = {key for c in GenericPack().constraints for key in c.context_keys}
        assert keys == {"as_of", "attributes", "entity_types"}

    def test_routing_hints_type_prefix(self) -> None:
        pack = GenericPack()
        hints = pack.routing_hints
        assert hints is not None
        assert "custom" in hints.type_prefixes

    def test_merge_normalizer_is_custom(self) -> None:
        pack = GenericPack()
        assert isinstance(pack.merge_normalizer, CustomNormalizer)

    def test_normalization_profile_present(self) -> None:
        pack = GenericPack()
        assert pack.normalization_profile is not None
        assert pack.normalization_profile == CUSTOM_NORMALIZATION_PROFILE


class TestGenericPackResolution:
    """End-to-end tests using a real SQLite fixture + Resolver."""

    @pytest.fixture()
    def pack_dir(self, tmp_path: Path) -> Path:
        return _build_custom_pack(tmp_path)

    @pytest.fixture()
    def resolver(self, pack_dir: Path):  # type: ignore[no-untyped-def]
        from resolvekit._core.api.resolver import Resolver

        return Resolver.from_datapacks(datapack_paths=[pack_dir])

    def test_exact_name_resolves(self, resolver) -> None:  # type: ignore[no-untyped-def]
        result = resolver.resolve("Widget")
        assert result.entity_id == "custom/w1"

    def test_exact_code_resolves(self, resolver) -> None:  # type: ignore[no-untyped-def]
        # Codes are stored in lowercase ("abc").
        result = resolver.resolve("abc")
        assert result.entity_id == "custom/w1"

    def test_near_miss_fuzzy_resolves(self, resolver) -> None:  # type: ignore[no-untyped-def]
        from resolvekit._core.model import ResolutionStatus

        result = resolver.resolve("Gadgett")
        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "custom/g1"

    def test_unrelated_string_is_no_match(self, resolver) -> None:  # type: ignore[no-untyped-def]
        from resolvekit._core.model import ResolutionStatus

        result = resolver.resolve("zzzunlikelyzzztoken9999")
        assert result.status == ResolutionStatus.NO_MATCH

    def test_parse_uses_custom_pack_policy_and_profile(
        self, pack_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from resolvekit._core.api.resolver import Resolver
        from resolvekit._core.registry import ParsePolicy, _pack_factories
        from resolvekit._core.util.normalization import (
            NormalizationProfile,
            TextNormalizer,
        )

        text = "an &#87;idget"
        with Resolver.from_datapacks(datapack_paths=[pack_dir], warm=False) as resolver:
            assert resolver.parse("Widget").entities
            assert not resolver.parse(text, include_nil=True).entities
            scoped = resolver.parse(
                "Widget", context={"entity_types": ["geo.country"]}, include_nil=True
            )
            assert not scoped.entities and not scoped.dropped_spans

        class PolicyPack(GenericPack):
            parse_policy = ParsePolicy(
                profile=CUSTOM_NORMALIZATION_PROFILE,
                index_prefixes=lambda types: frozenset() if types else None,
                blocks_short_input=lambda _surface, context: (
                    context.detected_types == frozenset({"custom.item"})
                ),
            )

            @property
            def normalization_profile(self) -> NormalizationProfile:
                return NormalizationProfile(decode_html_entities=True)

        monkeypatch.setitem(_pack_factories, "custom", PolicyPack)
        with Resolver.from_datapacks(datapack_paths=[pack_dir], warm=False) as resolver:
            scoped = resolver.parse(
                "Widget", context={"entity_types": ["custom.item"]}, include_nil=True
            )
            assert not scoped.entities and not scoped.dropped_spans
            (dropped,) = resolver.parse(text).dropped_spans
            assert (dropped.start, dropped.end, dropped.surface) == (
                3,
                len(text),
                "&#87;idget",
            )
            assert dropped.reason == "short_input"
            resolver._pack_normalizers["custom"] = TextNormalizer(
                CUSTOM_NORMALIZATION_PROFILE
            )
            assert not resolver.parse(text).dropped_spans
