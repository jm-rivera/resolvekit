"""Resolver construction.

Re-exports the names that ``resolver`` uses.
"""

from resolvekit._core.api.loading.module_catalog import (
    _resolve_requested_module_paths,
)
from resolvekit._core.api.loading.paths import _build_resolver_from_paths

__all__ = ["_build_resolver_from_paths", "_resolve_requested_module_paths"]
