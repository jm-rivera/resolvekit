"""Effective resolver catalogue verification and retention."""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from resolvekit.capabilities import Capability, Matcher
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.catalogue.identity import fingerprint
    from resolvekit.core.catalogue.snapshot import Snapshot
else:
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit.core.catalogue.identity": ["fingerprint"],
            "resolvekit.core.catalogue.snapshot": ["Snapshot"],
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
    matchers: Sequence[Matcher] = (),
    capability_types: Sequence[type[Capability]] = (),
) -> Resolver:
    """Open a verified portable bundle without discovery or downloads."""
    from resolvekit.core.catalogue.bundle import open_bundle as _open_bundle

    return _open_bundle(
        cls,
        path,
        strict=strict,
        matchers=matchers,
        capability_types=capability_types,
    )
