"""BYOD (bring-your-own-data) pipeline package.

This package provides the intake, schema, build, cache, and result modules for
``Resolver.from_records`` and ``Resolver.augment``.
"""

from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from resolvekit._core.byod.intake import (
        ByodData,
        ByodRecord,
        RecordSchema,
        read_records,
        validate_namespace,
    )
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit._core.byod.intake": [
                "ByodData",
                "ByodRecord",
                "RecordSchema",
                "read_records",
                "validate_namespace",
            ],
        },
        submodules=["intake", "result"],
    )

__all__ = [
    "ByodData",
    "ByodRecord",
    "RecordSchema",
    "read_records",
    "validate_namespace",
]
