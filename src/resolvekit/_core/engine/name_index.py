"""Builds, keeps and opens the index of the names of each store."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Final
from uuid import uuid4
from weakref import WeakValueDictionary

from resolvekit._core.matching import (
    Segment,
    build_segment,
    country_names,
)
from resolvekit._core.model import EntityRecord
from resolvekit._core.store import EntityStore, SQLiteEntityStore
from resolvekit._core.store.merging import MergingCompositeStore
from resolvekit._core.store.name_source import PackNames

logger = logging.getLogger(__name__)

_CHUNK: Final = 20_000
# A smaller index is built faster than its file is found.
_KEPT_FROM: Final = 200
# Those in use, by the digest of what they are built from.
_shared: Final = WeakValueDictionary[str, Segment]()


def segments_of(store: EntityStore) -> list[Segment]:
    """Return the indexes of a store. A later one replaces records of an earlier one."""
    if isinstance(store, MergingCompositeStore):
        return [*_base_segments(store._stores[0]), _overlay_segment(store)]
    return _base_segments(store)


def _base_segments(store: EntityStore) -> list[Segment]:
    source = store.name_source if isinstance(store, SQLiteEntityStore) else None
    if source is None:
        return [build_index(store, store.all_entity_ids())]
    prepared: list[Segment] = []
    rest: list[PackNames] = []
    for pack in source.packs:
        segment = None
        if pack.index is not None:
            segment = Segment.load(pack.index, source=pack.digest)
        if segment is None:
            rest.append(pack)
        else:
            prepared.append(segment)
    # The store keeps the record of the first pack that has an entity.
    prepared.reverse()
    if not rest:
        return prepared
    if shipped := _shipped_index(source.domain, rest):
        return [*prepared, shipped]
    parts = [source.key, *(pack.module_id for pack in rest), _rules()]
    key = hashlib.sha256("\n".join(parts).encode()).hexdigest()

    def build() -> Segment:
        ids = store.all_entity_ids().difference(*map(Segment.ids, prepared))
        return build_index(store, ids)

    return [*prepared, _kept(key, source.cache_dir, build)]


def shipped_index_file(domain: str, packs: Sequence[PackNames]) -> str:
    """Return the file below ``_data`` with the index of these packs, if there is one.

    resolvekit comes with one for its default packs of each domain, and with one for the
    countries alone.
    """
    name = packs[0].module_id if len(packs) == 1 else domain
    return f"names/{name}.names"


def digest_of_packs(packs: Iterable[PackNames]) -> str:
    """Return a digest of the databases that an index of several packs is built from."""
    listed = sorted(f"{pack.module_id} {pack.digest}" for pack in packs)
    return hashlib.sha256("\n".join(listed).encode()).hexdigest()


def _shipped_index(domain: str, packs: Sequence[PackNames]) -> Segment | None:
    """Return the index that resolvekit comes with for exactly these packs, if any."""
    key = digest_of_packs(packs)
    path = Path(str(files("resolvekit"))) / "_data" / shipped_index_file(domain, packs)
    segment = _shared.get(key) or _open_kept(path, key)
    if segment:
        _shared[key] = segment
    return segment


def _kept(key: str, folder: Path | None, build: Callable[[], Segment]) -> Segment:
    """Return the index under a key in *folder*, or build it and keep it there."""
    path = folder and folder / f"{key}.names"
    segment = _shared.get(key) or (path and _open_kept(path, key, verify=True))
    if not segment:
        segment = build()
        if path and len(segment) >= _KEPT_FROM:
            segment = _keep(segment, path, key)
    _shared[key] = segment
    return segment


@cache
def _rules() -> str:
    """Return a digest of the code and the data that an index depends on."""
    digest = hashlib.sha256()
    package = files("resolvekit")
    for folder in ("_core/matching", "_core/matching/data"):
        for file in sorted(package.joinpath(folder).iterdir(), key=lambda f: f.name):
            if file.is_file():
                digest.update(file.read_bytes())
    # It has the digest of the database that the names of countries are read from.
    digest.update(package.joinpath("_data/geo/countries/metadata.json").read_bytes())
    return digest.hexdigest()


def _open_kept(path: Path, key: str, *, verify: bool = False) -> Segment | None:
    try:
        return Segment.load(path, source=key, verify=verify)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError) as error:
        logger.debug("Ignoring the index at %s: %s", path, error)
        return None


def _keep(segment: Segment, path: Path, key: str) -> Segment:
    """Write an index for later processes, and return it from the file."""
    part = path.with_suffix(f".{uuid4().hex}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        segment.save(part, source=key)
        os.replace(part, path)
    except OSError as error:
        logger.debug("Cannot keep an index at %s: %s", path, error)
        with suppress(OSError):
            part.unlink(missing_ok=True)
        return segment
    return _open_kept(path, key) or segment


def _read_records(store: EntityStore, ids: Iterable[str]) -> dict[str, EntityRecord]:
    listed = sorted(ids)
    found: dict[str, EntityRecord] = {}
    for at in range(0, len(listed), _CHUNK):
        found.update(store.bulk_get_entities(listed[at : at + _CHUNK]))
    return found


def _own_names(store: EntityStore) -> set[tuple[str, str]] | None:
    """Return the IDs and names that the caller added, or None if all are theirs."""
    user = store._user_store() if isinstance(store, SQLiteEntityStore) else store
    if user is store:
        return None
    if user is None:
        return set()
    return {(row[1], row[-1]) for row in user.iter_names(with_name_meta=True)}


def build_index(
    store: EntityStore,
    ids: Collection[str],
    *,
    read: Callable[[list[str]], Mapping[str, EntityRecord]] | None = None,
) -> Segment:
    """Build the index of the records in *store* with *ids*.

    Args:
        store: Holds the records.
        ids: The IDs of the records to index.
        read: Reads the records that those only refer to. By default from *store*.
    """
    own = _own_names(store)

    def is_own(entity_id: str, name: str) -> bool:
        return own is None or (entity_id, name) in own

    return build_segment(
        _read_records(store, ids),
        read=read or store.bulk_get_entities,
        country_names=_bundled_country_names,
        own=is_own,
    )


def _overlay_segment(store: MergingCompositeStore) -> Segment:
    """Return the index of what the caller added to a pack."""
    added = store._stores[1:]
    ids = {eid for one in added for eid in one.all_entity_ids()}
    own = [_read_records(one, one.all_entity_ids()) for one in added]

    def names_of(record: EntityRecord) -> list[tuple[str, str]]:
        found = [one[record.entity_id] for one in own if record.entity_id in one]
        return [
            pair
            for one in found
            for pair in (
                (one.canonical_name, "canonical"),
                *((name.value, name.kind) for name in one.names),
            )
        ]

    return build_segment(
        _read_records(store, ids),
        read=store.bulk_get_entities,
        country_names=_bundled_country_names,
        names_of=names_of,
        own=lambda entity_id, name: True,
    )


@cache
def _bundled_countries() -> dict[str, EntityRecord]:
    path = files("resolvekit").joinpath("_data/geo/countries/entities.sqlite")
    store = SQLiteEntityStore(str(path), shipped=True)
    try:
        return _read_records(store, store.all_entity_ids())
    finally:
        store.close()


@cache
def _bundled_country_names() -> dict[str, frozenset[str]]:
    return country_names(_bundled_countries().values())


def bundled_country_segment(stores: Iterable[EntityStore]) -> Segment:
    """Return the index of resolvekit's countries, for a resolver without any.

    It is kept where the indexes of *stores* are.
    """
    file = files("resolvekit").joinpath("_data/geo/countries/metadata.json")
    metadata = json.loads(file.read_bytes())
    pack = PackNames(metadata["module_id"], metadata["checksums"]["sqlite"], index=None)
    if shipped := _shipped_index(metadata["domain_pack_id"], [pack]):
        return shipped
    sources = [s.name_source for s in stores if isinstance(s, SQLiteEntityStore)]
    folders = [source.cache_dir for source in sources if source]

    def build() -> Segment:
        return build_segment(
            _bundled_countries(),
            read=lambda ids: {},
            country_names=_bundled_country_names,
        )

    return _kept(_rules(), next(filter(None, folders), None), build)
