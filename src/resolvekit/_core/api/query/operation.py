"""Keep one admitted resolver operation alive across all nested rows and spans."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from resolvekit._core.errors_base import ResolverClosedError

if TYPE_CHECKING:
    from resolvekit._core.api.resolver import Resolver


class Operation:
    """Coordinate admission with close without holding locks during application code."""

    __slots__ = ("lock", "resolver")

    def __init__(self, resolver: Resolver):
        self.resolver = resolver

    def __enter__(self) -> None:
        resolver = self.resolver
        self.lock = resolver._call_lock
        with self.lock:
            if resolver._closed:
                raise ResolverClosedError("Resolver has been closed")
            resolver._active_calls += 1

    def __exit__(self, *_: object) -> None:
        resolver = self.resolver
        # A fork inside this operation gave the child a fresh lock and count.
        if resolver._call_lock is not self.lock:
            return
        with self.lock:
            resolver._active_calls -= 1
            retire = resolver._closed and not resolver._active_calls
        if retire:
            try:
                resolver._close_runtime()
            except Exception:
                # A deferred application cleanup error belongs to the owner
                # that requested close. Preserve the active caller's outcome.
                logging.getLogger(__name__).exception(
                    "Deferred resolver cleanup failed"
                )
