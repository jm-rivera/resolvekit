"""Shared build utilities for DataPacks."""

from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from resolvekit._shared.build.base_builder import BaseDataPackBuilder
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit._shared.build.base_builder": ["BaseDataPackBuilder"],
        },
        submodules=["base_builder", "schema", "spelling"],
    )

__all__ = [
    "BaseDataPackBuilder",
]
