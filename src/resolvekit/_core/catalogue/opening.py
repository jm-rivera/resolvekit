"""Transactional opening of independent resolvers on an existing catalogue."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import replace
from typing import TYPE_CHECKING

from resolvekit._core.catalogue.identity import (
    fingerprint,
    verify_registered_pack_types,
)
from resolvekit._core.datapack import retained_inputs_only
from resolvekit._core.errors_base import FingerprintError

if TYPE_CHECKING:
    from pathlib import Path

    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.catalogue.options import OpenOptions
    from resolvekit._core.catalogue.selection import (
        CatalogueSelection,
        SharedDirectory,
    )
    from resolvekit._core.datapack import CompositionCache


def open_catalogue(
    cls: type[Resolver],
    options: OpenOptions,
    *,
    paths: list[Path],
    domains: Sequence[str],
    directories: Sequence[SharedDirectory],
    cache: CompositionCache | None,
    original: CatalogueSelection | None = None,
    expected_id: str | None = None,
    ids_follow_rows: bool = False,
) -> Resolver:
    """Verify before transferring ownership or starting background work.

    Live peers preserve file generations. Retained opens also require the
    expected identity. The caller has verified the files of an imported bundle.
    """
    if original is not None:
        original.assert_unchanged()
    if expected_id is not None:
        verify_registered_pack_types(domains)
    cold = replace(options, warm=False).factory_kwargs(reopening=True)
    with retained_inputs_only(cache) if cache is not None else nullcontext():
        child = cls.from_datapacks(datapack_paths=[*paths], **cold)
    child._ids_follow_rows = ids_follow_rows
    return finish_open(
        child,
        directories,
        warm=options.warm,
        original=original,
        expected_id=expected_id,
    )


def finish_open(
    child: Resolver,
    directories: Sequence[SharedDirectory],
    *,
    warm: bool,
    original: CatalogueSelection | None = None,
    expected_id: str | None = None,
) -> Resolver:
    """Commit a cold open only after verification and owner transfer succeed."""
    try:
        if original is not None:
            original.verify_reopen(child._selection)
        else:
            child._selection.assert_unchanged()
        if expected_id is not None and fingerprint(child) != expected_id:
            raise FingerprintError(
                "Opened resolver fingerprint differs from the retained identity"
            )
        for directory in directories:
            child._retain_directory(directory)
        if warm:
            child._start_background_warmup()
        return child
    except BaseException:
        child.close()
        raise
