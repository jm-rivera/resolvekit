"""Bounded Data Commons org source adapter."""

from __future__ import annotations

from typing import Any

from resolvekit.builder.sources.datacommons.adapter import DataCommonsSourceAdapter
from resolvekit.builder.sources.datacommons.org.profile import ORG_DOMAIN_SPEC


class DataCommonsOrgSourceAdapter(DataCommonsSourceAdapter):
    """Bounded org extraction adapter backed by Data Commons."""

    def __init__(self, **kwargs: Any):
        super().__init__(ORG_DOMAIN_SPEC, **kwargs)
