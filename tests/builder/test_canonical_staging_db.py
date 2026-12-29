"""Tests for canonical_staging_db, which picks the staging DB for a domain."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from resolvekit.builder.geo_shared import (
    COVERAGE_UNITS,
    GeoSharedStore,
)
from resolvekit.builder.pipeline.geo_staging import canonical_staging_db
from resolvekit.builder.pipeline.types import BuildExecutionError
from resolvekit.builder.sqlite import ensure_sqlite_schema, staging_db_path


def _make_recipe(domain: str) -> SimpleNamespace:
    return SimpleNamespace(
        domain=domain,
        entity_filter=SimpleNamespace(include_entity_types=None),
    )


def _make_context(
    tmp_path: Path,
    *,
    domain_in_plan: str = "geo",
    staging_dir: Path | None = None,
) -> SimpleNamespace:
    staging = staging_dir or (tmp_path / "staging")
    staging.mkdir(parents=True, exist_ok=True)

    shared = GeoSharedStore(tmp_path / "shared_geo")
    shared.ensure_paths()

    return SimpleNamespace(
        staging_dir=staging,
        geo_shared=shared,
        plan=SimpleNamespace(recipes=[_make_recipe(domain_in_plan)]),
    )


def _mark_all_units_ready(shared: GeoSharedStore, run_id: str = "test-run") -> None:
    """Mark every coverage unit ready so canonical_staging_db returns the shared DB."""
    with shared.refresh_lock():
        for unit_name in COVERAGE_UNITS:
            shared.mark_refreshing(unit_name, run_id, locked=True)
            shared.mark_ready(unit_name, run_id, entity_count=1, locked=True)


def test_canonical_staging_db_returns_shared_for_ready_geo(tmp_path: Path) -> None:
    ctx = _make_context(tmp_path, domain_in_plan="geo")
    _mark_all_units_ready(ctx.geo_shared)

    result = canonical_staging_db(ctx, "geo", phase="package")

    assert result == ctx.geo_shared.db_path
    assert result is not None


def test_canonical_staging_db_raises_for_incomplete_geo_with_run_local(
    tmp_path: Path,
) -> None:
    ctx = _make_context(tmp_path, domain_in_plan="geo")
    # Coverage units start not ready. The run-local DB must exist for the raise.
    run_local = staging_db_path(ctx.staging_dir, "geo")
    ensure_sqlite_schema(run_local)

    with pytest.raises(BuildExecutionError, match="incomplete"):
        canonical_staging_db(ctx, "geo", phase="reconcile")


def test_canonical_staging_db_returns_none_for_geo_not_required(tmp_path: Path) -> None:
    # An org-only plan requires no geo units.
    ctx = _make_context(tmp_path, domain_in_plan="org")

    result = canonical_staging_db(ctx, "geo", phase="enrich")

    assert result is None


def test_canonical_staging_db_returns_run_local_for_non_geo(tmp_path: Path) -> None:
    ctx = _make_context(tmp_path, domain_in_plan="org")
    run_local = staging_db_path(ctx.staging_dir, "org")
    ensure_sqlite_schema(run_local)

    result = canonical_staging_db(ctx, "org", phase="validate")

    assert result == run_local


def test_canonical_staging_db_returns_none_for_non_geo_no_run_local(
    tmp_path: Path,
) -> None:
    ctx = _make_context(tmp_path, domain_in_plan="org")
    result = canonical_staging_db(ctx, "org", phase="enrich")

    assert result is None


def test_legacy_resolvers_deleted_from_geo_staging() -> None:
    import resolvekit.builder.pipeline.geo_staging as geo_staging_mod

    assert not hasattr(geo_staging_mod, "_resolve_staging_db"), (
        "_resolve_staging_db still present — was it deleted from geo_staging.py?"
    )
    assert not hasattr(geo_staging_mod, "_enrichment_target_db"), (
        "_enrichment_target_db still present — was it deleted from geo_staging.py?"
    )
