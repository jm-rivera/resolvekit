"""Effective resolver catalogue verification and retention."""

from resolvekit.core.catalogue.identity import fingerprint
from resolvekit.core.catalogue.snapshot import Snapshot

__all__ = ["Snapshot", "fingerprint"]
