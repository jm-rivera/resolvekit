"""Effective resolver catalogue verification and retention."""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.catalogue.identity import fingerprint
    from resolvekit._core.catalogue.snapshot import Snapshot
    from resolvekit.capabilities import Capability
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit._core.catalogue.identity": ["fingerprint"],
            "resolvekit._core.catalogue.snapshot": ["Snapshot"],
        },
        submodules=[
            "identity",
            "inputs",
            "opening",
            "options",
            "retained",
            "selection",
            "snapshot",
        ],
    )

__all__ = ["Snapshot", "fingerprint", "open_bundle"]


def open_bundle(
    cls: type[Resolver],
    path: str | Path,
    *,
    strict: bool = False,
    capability_types: Sequence[type[Capability]] = (),
) -> Resolver:
    """Open a verified portable bundle without discovery or downloads."""
    from resolvekit._core.catalogue.bundle import open_bundle as _open_bundle

    return _open_bundle(
        cls,
        path,
        strict=strict,
        capability_types=capability_types,
    )
