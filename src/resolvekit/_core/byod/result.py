"""The report on the rows that an overlay linked."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.byod.build import ByodBuildOutcome


@dataclass(frozen=True)
class AugmentResult:
    """How the rows of one overlay were used, with the composed resolver attached.

    Returned by ``augment(return_report=True)``, and for each overlay of a recipe
    by ``from_spec(return_report=True)``. Every row is in exactly one count.

    Attributes:
        resolver: New ``Resolver`` composing the base and every overlay.
        linked: Number of rows successfully linked to a base entity.
        minted: Number of rows that became new entities (``on_miss="mint"``).
        skipped: Number of rows left unlinked and unminted, excluding ambiguity.
        ambiguous: Number of rows with >1 base match (always skipped).
        errors: One message for each skipped and ambiguous row, in the order of the
            rows. It gives the position of the row, counted from 0, and the reason,
            such as no match, a missing or invalid link key, or the IDs of the
            entities that match. ``on_miss="error"`` raises
            :class:`~resolvekit.errors.RecordsError` instead. A linked or new row has
            a message for each code that it gives its entity and that another entity
            also has, or had before the row created a new one. A row that links by a
            code to an entity with another ID and another name has one too.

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


def overlay_report(resolver: Resolver, outcome: ByodBuildOutcome) -> AugmentResult:
    """Attach the row counts of a built overlay to the resolver that uses it."""
    return AugmentResult(
        resolver=resolver,
        linked=outcome.linked,
        minted=outcome.minted,
        skipped=outcome.skipped,
        ambiguous=outcome.ambiguous,
        errors=outcome.errors,
    )
