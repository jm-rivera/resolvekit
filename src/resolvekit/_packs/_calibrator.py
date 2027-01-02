"""Loads the calibrator of a pack."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit._core.registry import DomainPack
    from resolvekit.calibration.models import Calibrator


def load_pack_calibrator(
    path: str | None, pack: DomainPack, *, builtin_domain: str
) -> Calibrator | None:
    """Return the calibrator at *path*, or None without one.

    The ID of *pack* is read only with a path, since a subclass can set it later. A
    pack registered under its own ID accepts a calibrator for that ID and for the
    built-in domain that it extends.
    """
    if path is None:
        return None
    # Packs without a calibrator do not need the calibration extra.
    from resolvekit.calibration.models import load_calibrator

    calibrator = load_calibrator(path)
    if calibrator.domain not in {pack.pack_id, builtin_domain}:
        raise ValueError(
            f"Calibrator domain {calibrator.domain!r} does not match pack "
            f"{pack.pack_id!r}"
        )
    return calibrator
