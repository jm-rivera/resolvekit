"""Retain an effective resolver for independent offline opens."""

from __future__ import annotations

import os
import tempfile
import threading
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Self

from resolvekit.core.catalogue.identity import fingerprint
from resolvekit.core.catalogue.opening import open_catalogue
from resolvekit.core.catalogue.retained import RetainedCatalogue, retain_catalogue
from resolvekit.core.errors_base import FingerprintError
from resolvekit.core.util.normalization import TextNormalizer

if TYPE_CHECKING:
    from resolvekit.core.api.loading.selection import SharedDirectory
    from resolvekit.core.api.resolver import Resolver, _ResolverLoadOptions


class Snapshot:
    """A verified catalogue kept alive independently of its source resolver.

    Use as a context manager or call :meth:`close` when finished. Resolvers
    opened from this snapshot continue to own their data until they close.
    """

    def __init__(
        self,
        resolver_type: type[Resolver],
        identity: str,
        retained: RetainedCatalogue,
        directory: SharedDirectory,
        options: _ResolverLoadOptions,
    ) -> None:
        self._resolver_type = resolver_type
        self._id = identity
        self._retained = retained
        self._directory = directory
        self._options = options
        self._pid = os.getpid()
        self._lock = threading.Lock()
        self._release = weakref.finalize(self, directory.acquire())

    @property
    def id(self) -> str:
        """Verified fingerprint of every resolver opened from this snapshot."""
        return self._id

    @property
    def size_bytes(self) -> int:
        """Size of the retained catalogue and its auxiliary files."""
        return self._retained.size_bytes

    @classmethod
    def capture(cls, resolver: Resolver) -> Self:
        """Privately retain the data and options of a live resolver."""
        from resolvekit.core.api.loading.selection import SharedDirectory

        if resolver._owner_pid != os.getpid():
            raise FingerprintError(
                "Open a new resolver after fork to capture a snapshot"
            )
        with resolver._reserve_files() as cleanup:
            identity = fingerprint(resolver)
            options = resolver._open_options()
            if isinstance(options["default_to"], list):
                options["default_to"] = list(options["default_to"])
            directory = SharedDirectory(
                Path(tempfile.mkdtemp(prefix="resolvekit-snapshot-"))
            )
            cleanup.callback(directory.acquire())
            try:
                retained = retain_catalogue(
                    resolver._selection, resolver._artifact_uses, directory.path
                )
                if fingerprint(resolver) != identity:
                    raise FingerprintError(
                        "The resolver changed during snapshot capture"
                    )
            except (OSError, ValueError) as exc:
                raise FingerprintError(
                    f"Cannot retain the effective catalogue: {exc}"
                ) from exc
            return cls(type(resolver), identity, retained, directory, options)

    def _acquire(self) -> Callable[[], None]:
        """Keep the bytes live while an open or export is in flight."""
        if os.getpid() != self._pid:
            raise RuntimeError("Open a new snapshot after fork")
        with self._lock:
            if not self._release.alive:
                raise RuntimeError("The snapshot is closed")
            return self._directory.acquire()

    def open(self) -> Resolver:
        """Open a fresh runtime on the retained catalogue without discovery."""
        release = self._acquire()
        try:
            options = self._options.copy()
            if (normalizer := options["normalizer"]) is not None:
                options["normalizer"] = TextNormalizer(normalizer._profile)
            return open_catalogue(
                self._resolver_type,
                options,
                paths=self._retained.paths,
                domains=self._retained.selection.domains,
                directories=(self._directory,),
                cache=self._directory.path / "composed",
                original=self._retained.selection,
                expected_id=self.id,
            )
        except (OSError, ValueError) as exc:
            raise FingerprintError(
                f"Cannot reopen the retained snapshot: {exc}"
            ) from exc
        finally:
            release()

    def export(self, path: str | Path) -> Path:
        """Export this snapshot atomically to a new directory for offline replay."""
        from resolvekit.core.catalogue.bundle import export_bundle

        return export_bundle(self, path)

    def close(self) -> None:
        """Release the snapshot and prevent new opens."""
        if os.getpid() != self._pid:
            self._release.detach()
            return
        with self._lock:
            self._release()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
