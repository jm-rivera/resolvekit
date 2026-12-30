"""Tells whether a stored name that SymSpell indexes lack can be near a query."""

import contextlib
import hashlib
import json
import logging
import weakref
from collections.abc import Generator, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.store import EntityStore

if TYPE_CHECKING:
    from resolvekit._shared.sources.symspell_base import SymSpellSource

logger = logging.getLogger(__name__)

# Reading the names of a store beside more words than this delays a query too much.
# It then waits until this many compound lookups have run, which take about as long.
_QUICK_CHECK_WORDS = 20_000
_CHECK_AFTER_COMPOUNDS = 100

# With more names missing than this, a compound lookup is always worth a try.
_GAP_MAX_NAMES = 15_000

# What is kept for a store in place of the index of its gap.
_UNREAD, _UNKNOWN, _TOO_LARGE = object(), object(), object()


class NameGap:
    """The stored names that no index of a group of sources has.

    ``lookup`` finds any word of its index within the allowed edits. A stored name
    near a query is thus found by the ``lookup`` of one source in the group, or it is
    in the gap.
    """

    def __init__(self, source: "SymSpellSource") -> None:
        self._sources = [source]
        # The gap of each store as an index.
        self._gaps: weakref.WeakKeyDictionary[EntityStore, Any] = (
            weakref.WeakKeyDictionary()
        )
        # Lookups that knowing the gap might have saved.
        self._compound_lookups = 0

    def add(self, source: "SymSpellSource") -> None:
        """Count the words of *source* as present too."""
        self._sources.append(source)
        self.forget()

    def forget(self) -> None:
        """Find every gap again. Call this after the words of a source change."""
        self._gaps = weakref.WeakKeyDictionary()

    def may_have_near(
        self,
        text: str,
        store: EntityStore,
        source: "SymSpellSource",
        *,
        max_distance: int,
        deadline: float | None = None,
    ) -> bool:
        """Tell whether *store* may have a name near *text* that *source* lacks.

        It may if it can gain names or cannot list them, as a custom store can. It
        also may while another source in the group is not built, because that one may
        not be needed for this query.
        """
        # Words that change meanwhile replace this, so an old gap is not kept.
        gaps = self._gaps
        built = all(each._built for each in self._sources)
        indexes = [each._sym_spell for each in self._sources if each._sym_spell]
        if not getattr(store, "_rows_are_fixed", False) or not built or not indexes:
            return True
        try:
            gap = gaps.get(store, _UNREAD)
        except TypeError:  # The store has no hash or allows no weak reference.
            return True
        if gap is _UNREAD:
            gap = gaps.setdefault(store, self._read(store, indexes))
        if gap is _UNKNOWN:
            gap = self._find(store, indexes, deadline)
            # Another thread may have found it meanwhile, so do not put this back.
            if gap is not _UNKNOWN:
                gaps[store] = gap
        if gap is _UNKNOWN or gap is _TOO_LARGE:
            return True
        own = source._sym_spell
        return any(
            index.has_near(text, max_distance)
            for index in [gap, *indexes]
            if index is not own
        )

    def _read(self, store: EntityStore, indexes: list[Any]) -> Any:
        """Return the gap of a large store that the compiled cache has kept."""
        path = self._cache_path(store) if _is_large(indexes) else None
        payload = self._cache_owner._read_cache(path) if path is not None else None
        return _UNKNOWN if payload is None else _index_of(json.loads(payload), indexes)

    def _find(
        self, store: EntityStore, indexes: list[Any], deadline: float | None
    ) -> Any:
        """Compare the names of *store* with the words, if that is worth it now."""
        path = None
        large = _is_large(indexes)
        self._compound_lookups += large
        if deadline is not None:
            return _UNKNOWN
        if large:
            if self._compound_lookups <= _CHECK_AFTER_COMPOUNDS:
                return _UNKNOWN
            # Other threads need not read the names too.
            self._compound_lookups = 0
            path = self._cache_path(store)
        try:
            names = _missing(store, indexes)
        except NotImplementedError:
            return _TOO_LARGE
        except ResolverClosedError:
            raise
        except Exception:
            # It may work next time.
            logger.debug("Could not read the names of a store", exc_info=True)
            return _UNKNOWN
        # The words that changed meanwhile have no path, or another one.
        if path is not None and path == self._cache_path(store):
            payload = json.dumps(names).encode()
            self._cache_owner._write_cache(path, lambda: payload)
        return _index_of(names, indexes)

    @property
    def _cache_owner(self) -> "SymSpellSource":
        """The source that clears the cache of old files when its index changes."""
        return next(
            (s for s in self._sources if s._use_compiled_cache), self._sources[0]
        )

    def _cache_path(self, store: EntityStore) -> Path | None:
        """Return where the gap is cached for these exact words and names."""
        snapshot = getattr(store, "_snapshot", None)
        owner = self._cache_owner
        if snapshot is None or not owner._use_compiled_cache:
            return None
        keys = [source._words_key() for source in self._sources]
        if None in keys:
            return None
        # One digest, because several would make the path too long for Windows.
        everything = json.dumps([_GAP_MAX_NAMES, snapshot.digest, *keys]).encode()
        return owner._cache_path(f"gap-{hashlib.sha256(everything).hexdigest()}")


def _is_large(indexes: list[Any]) -> bool:
    return sum(index.word_count for index in indexes) > _QUICK_CHECK_WORDS


def _missing(store: EntityStore, indexes: Iterable[Any]) -> list[str] | None:
    """Return the names in *store* that no index has, or None if there are too many."""
    known: set[str] = set().union(*(index.iter_words() for index in indexes))
    missing: set[str] = set()
    rows = cast(Generator[tuple[str, str]], store.iter_names())
    # Close on an early exit too, because the iterator holds a connection.
    with contextlib.closing(rows):
        for name, _ in rows:
            if name not in known:
                missing.add(name)
                if len(missing) > _GAP_MAX_NAMES:
                    return None
    return sorted(missing)


def _index_of(names: list[str] | None, indexes: list[Any]) -> Any:
    """Return an index of *names* with the parameters of the other *indexes*."""
    if names is None:
        return _TOO_LARGE
    index = indexes[0].empty_copy()
    index.load(dict.fromkeys(names, 1))
    return index
