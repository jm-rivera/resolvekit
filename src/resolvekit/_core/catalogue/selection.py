"""The ordered data selected for an open resolver, independent of its stores."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from resolvekit._core.errors_base import ResolverClosedError

if TYPE_CHECKING:
    from pathlib import Path

    from resolvekit._core.datapack import LoadedDataPack


@dataclass(frozen=True, slots=True)
class CatalogueSelection:
    """Preserve domain, module and overlay order when opening a peer."""

    bases: tuple[LoadedDataPack, ...]
    overlays: tuple[LoadedDataPack, ...]

    @property
    def domains(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(pack.pack_id for pack in self.bases))

    @property
    def packs(self) -> tuple[LoadedDataPack, ...]:
        return self.bases + self.overlays

    def assert_unchanged(self) -> None:
        for pack in self.packs:
            pack.assert_unchanged()
            pack.assert_artifacts_unchanged()

    def verify_reopen(self, reopened: CatalogueSelection) -> None:
        self.assert_unchanged()
        reopened.assert_unchanged()
        if (
            len(self.bases) != len(reopened.bases)
            or len(self.overlays) != len(reopened.overlays)
            or any(
                not old.matches_generation(new)
                for old, new in zip(self.packs, reopened.packs, strict=True)
            )
        ):
            raise ValueError("The catalogue changed while opening a new resolver")


class SharedDirectory:
    """Delete a private build after the final independent reader releases it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._pid = os.getpid()
        self._lock = threading.Lock()
        self._users = 0
        self._removed = False

    def acquire(self) -> Callable[[], None]:
        if self._pid != os.getpid():
            raise RuntimeError("Open a new catalogue after fork")
        with self._lock:
            if self._removed:
                raise ResolverClosedError(
                    "The private catalogue has already been released"
                )
            self._users += 1
        released = False

        def release() -> None:
            nonlocal released
            if self._pid != os.getpid():
                return
            with self._lock:
                if released:
                    return
                released = True
                self._users -= 1
                if self._users:
                    return
                self._removed = True
            shutil.rmtree(self.path, ignore_errors=True)

        return release
