"""Retain an effective resolver for independent offline opens."""

from __future__ import annotations

import os
import tempfile
import threading
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Self

from resolvekit.core.catalogue.identity import fingerprint, verify_registered_pack_types
from resolvekit.core.catalogue.retained import RetainedCatalogue, retain_catalogue
from resolvekit.core.datapack import retained_inputs_only
from resolvekit.core.errors_base import FingerprintError
from resolvekit.core.util.normalization import TextNormalizer

if TYPE_CHECKING:
    from resolvekit.core.api.loading.selection import SharedDirectory
    from resolvekit.core.api.resolver import Resolver, _ResolverLoadOptions


def _release_in_owner_process(pid: int, release: Callable[[], None]) -> None:
    if os.getpid() == pid:
        release()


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
        self._release = weakref.finalize(
            self, _release_in_owner_process, self._pid, directory.acquire()
        )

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
            return self._open()
        finally:
            release()

    def _open(self) -> Resolver:
        selection = self._retained.selection
        options = self._options.copy()
        options["warm"] = False
        if (normalizer := options["normalizer"]) is not None:
            options["normalizer"] = TextNormalizer(normalizer._profile)
        resolver: Resolver | None = None
        try:
            selection.assert_unchanged()
            verify_registered_pack_types(selection.domains)
            with retained_inputs_only(self._directory.path / "composed"):
                resolver = self._resolver_type.from_datapacks(
                    datapack_paths=[*self._retained.paths],
                    domains=list(selection.domains),
                    **options,
                )
            selection.verify_reopen(resolver._selection)
            if fingerprint(resolver) != self.id:
                raise FingerprintError(
                    "The opened resolver differs from the retained snapshot"
                )
            resolver._retain_directory(self._directory)
            if self._options["warm"]:
                resolver._start_background_warmup()
            return resolver
        except BaseException as exc:
            if resolver is not None:
                resolver.close()
            if isinstance(exc, (OSError, ValueError)):
                raise FingerprintError(
                    f"Cannot reopen the retained snapshot: {exc}"
                ) from exc
            raise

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
