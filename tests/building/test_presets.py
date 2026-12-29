"""Tests for high-level builder preset plans."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from resolvekit.builder.models import BuildOptions, EntityFilter
from resolvekit.builder.module_catalog import (
    GEO_MAX_ADMIN_DEPTH,
)
from resolvekit.builder.presets import geo, org


def test_geo_preset_returns_expected_module_split(tmp_path: Path) -> None:
    options = BuildOptions(
        build_root=tmp_path / "build",
        datapacks_root=tmp_path / "datapacks",
        reports_root=tmp_path / "reports",
    )

    plan = geo(options)

    assert [recipe.module_id for recipe in plan.recipes] == [
        "geo.countries",
        *(f"geo.admin{level}" for level in range(1, GEO_MAX_ADMIN_DEPTH + 1)),
        "geo.cities",
        "geo.regions",
        "geo.continental_unions",
        "geo.continents",
    ]
    assert plan.options == options
    assert plan.recipes[0].entity_filter.include_entity_types == ["geo.country"]
    assert all(
        recipe.entity_filter.include_relation_targets is False
        for recipe in plan.recipes
    )
    assert all(recipe.module_dependencies == [] for recipe in plan.recipes)


def test_org_preset_returns_explicit_org_module_split(tmp_path: Path) -> None:
    options = BuildOptions(
        build_root=tmp_path / "build",
        datapacks_root=tmp_path / "datapacks",
        reports_root=tmp_path / "reports",
    )

    plan = org(options)

    assert [recipe.module_id for recipe in plan.recipes] == [
        "org.providers",
        "org.lenders",
        "org.political_parties",
        "org.companies",
        "org.governments",
        "org.igos",
        "org.data_sources",
        "org.channels",
    ]
    assert plan.options == options
    assert plan.recipes[0].entity_filter.include_entity_types == [
        "org.development_finance_provider"
    ]
    assert plan.recipes[0].entity_filter.include_relation_targets is False
    assert all(recipe.module_dependencies == [] for recipe in plan.recipes)
    assert plan.recipes[3].entity_filter.include_entity_types == [
        "org.company",
        "org.corporation",
        "org.subsidiary",
    ]


def test_entity_filter_refuses_an_unknown_field() -> None:
    # An ignored field would export every entity.
    with pytest.raises(ValidationError):
        EntityFilter.model_validate({"include_entity_ids": ["country/FRA"]})
