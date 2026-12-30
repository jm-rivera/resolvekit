"""Link a pack builder to a base pack on disk."""

from collections.abc import Iterator
from contextlib import contextmanager

from resolvekit._core.store.sqlite import SQLiteEntityStore


@contextmanager
def link_to_base(builder, base_dir, normalizer) -> Iterator[SQLiteEntityStore]:
    """Configure *builder* for linking and yield the store to link against."""
    builder.configure_byod("verified", normalizer=normalizer)
    store = SQLiteEntityStore(base_dir / "entities.sqlite")
    try:
        yield store
    finally:
        store.close()
