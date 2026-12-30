"""Data built from an entity store, kept until the store is closed or collected."""

import weakref
from collections import OrderedDict

from resolvekit._core.store.interface import EntityStore


class StoreEntries[T](OrderedDict[tuple, T]):
    """What was built from one store. No value may hold the store."""

    finalizer: weakref.finalize | None = None

    # Set only for a store that allows no weak reference.
    held_store: EntityStore | None = None


# Keyed by id(store), because a custom store may define equality or have no hash.
type StoreCache[T] = dict[int, StoreEntries[T]]


def entries_for[T](cache: StoreCache[T], store: EntityStore) -> StoreEntries[T]:
    """Return the entries of *store*, which leave *cache* when it is collected."""
    entries = cache.get(id(store))
    if entries is None:
        entries = cache.setdefault(id(store), StoreEntries())
        # Runs before another store can get the same ID. The garbage collector may
        # call it on any thread, so it takes no lock: dict.pop is atomic.
        try:
            entries.finalizer = weakref.finalize(store, cache.pop, id(store), None)
            entries.finalizer.atexit = False
        except TypeError:
            entries.held_store = store
    return entries


def drop_entries[T](cache: StoreCache[T], store: EntityStore) -> None:
    """Remove the entries of *store*."""
    entries = cache.pop(id(store), None)
    if entries is not None and entries.finalizer is not None:
        entries.finalizer.detach()
