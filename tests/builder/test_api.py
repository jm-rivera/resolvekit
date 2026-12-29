"""Tests for resolvekit.builder.api error contract and cache inspection."""

from __future__ import annotations

from pathlib import Path

from resolvekit.builder.api import _inspect_geo_from_cache
from resolvekit.builder.geo_shared import GeoSharedStore
from resolvekit.builder.models import BuildOptions, BuildPlan, ModuleRecipe


def _make_plan(tmp_path: Path) -> BuildPlan:
    """Minimal BuildPlan with tmp_path as the build root."""
    options = BuildOptions(build_root=tmp_path)
    return BuildPlan(
        recipes=[ModuleRecipe(module_id="geo.countries", domain="geo")],
        options=options,
    )


def test_cache_miss_when_shared_root_absent(tmp_path: Path) -> None:
    plan = _make_plan(tmp_path)
    result = _inspect_geo_from_cache(plan, [], True)
    assert result is None


def test_cache_miss_when_manifest_absent(tmp_path: Path) -> None:
    plan = _make_plan(tmp_path)
    shared_root = plan.options.shared_geo_root
    shared_root.mkdir(parents=True)

    result = _inspect_geo_from_cache(plan, [], True)
    assert result is None


def test_cache_miss_on_corrupt_manifest_json(tmp_path: Path) -> None:
    """Invalid JSON in manifest.json is a cache miss, not an error."""
    plan = _make_plan(tmp_path)
    store = GeoSharedStore(plan.options.shared_geo_root)
    store.ensure_paths()
    store.manifest_path.write_text("{not valid json")

    result = _inspect_geo_from_cache(plan, [], True)
    assert result is None


def test_cache_miss_on_schema_invalid_manifest(tmp_path: Path) -> None:
    plan = _make_plan(tmp_path)
    store = GeoSharedStore(plan.options.shared_geo_root)
    store.ensure_paths()
    store.manifest_path.write_text('{"schema_version": "not-an-int"}')

    result = _inspect_geo_from_cache(plan, [], True)
    assert result is None


def test_cache_miss_when_no_units_ready(tmp_path: Path) -> None:
    plan = _make_plan(tmp_path)
    store = GeoSharedStore(plan.options.shared_geo_root)
    store.ensure_paths()
    # Default manifest has all units in INVALID state.

    result = _inspect_geo_from_cache(plan, ["geo.country"], True)
    assert result is None
