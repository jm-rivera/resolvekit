"""AugmentResult — diagnostics dataclass returned by Resolver.augment."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit.core.api.resolver import Resolver


@dataclass(frozen=True)
class AugmentResult:
    """Diagnostics from an augment() call, with the composed resolver attached.

    Attributes:
        resolver: New ``Resolver`` composing the base + the built overlay.
        linked: Number of rows successfully linked to a base entity.
        minted: Number of rows that became new entities (``on_miss="mint"``).
        skipped: Number of rows left unlinked and unminted, excluding ambiguity.
        ambiguous: Number of rows with >1 base match (always skipped).
        errors: Diagnostics for skipped rows, such as a missing or invalid link
            key or a missing mint label. ``on_miss="error"`` raises immediately.

    Note:
        When ``augment`` reuses a previously cached overlay (``cache=True`` and
        identical inputs), the tally fields ``linked``, ``minted``, ``skipped``,
        and ``ambiguous`` are read from a ``byod_tally.json`` sidecar persisted
        alongside the pack at build time.  The values are identical to those
        returned by the original fresh build.
    """

    resolver: Resolver
    linked: int
    minted: int
    skipped: int
    ambiguous: int
    errors: list[str]
