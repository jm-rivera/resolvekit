"""High-level preset build plans."""

from __future__ import annotations

from resolvekit.builder.models import BuildOptions, BuildPlan
from resolvekit.builder.module_catalog import (
    build_plan_from_entries,
    geo_entries,
    org_entries,
)


def geo(options: BuildOptions | None = None) -> BuildPlan:
    """Return the expanded curated geo module build plan."""
    return build_plan_from_entries(geo_entries(), options=options)


def org(options: BuildOptions | None = None) -> BuildPlan:
    """Return the explicit org module build plan."""
    return build_plan_from_entries(org_entries(), options=options)
