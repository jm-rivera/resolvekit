"""Exact name lookup for text typed without its accents."""

import threading
import time
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import Protocol, override
from weakref import WeakKeyDictionary

from resolvekit._core.engine import CandidateSource
from resolvekit._core.engine.tier_utils import LITERAL_TIERS
from resolvekit._core.model import CandidateEvidence, GenerationContext, MatchTier
from resolvekit._core.store import EntityStore
from resolvekit._core.util.fork import reset_in_forked_child
from resolvekit._core.util.normalization import fold_to_keyboard, straighten_punctuation
from resolvekit._core.util.string_table import PackedStrings, StringTable

# A shorter text without accents reads as an abbreviation.
_SHORTEST_NAME = 4


class _FoldedNames:
    """The accented names that each unaccented spelling stands for."""

    def __init__(self, accented: Collection[str] = ()) -> None:
        self._names = PackedStrings()

        def spellings() -> Iterator[str]:
            for name in sorted(accented):
                spelling = fold_to_keyboard(name)
                if spelling is not None:
                    self._names.append(name)
                    yield spelling

        # The spelling of each name, under the same number.
        self._spellings = StringTable(spellings())

    def names_for(self, spelling: str) -> tuple[str, ...]:
        return tuple(self._names.at(self._spellings.find(spelling)))


class AccentedNames:
    """Finds the stored names that a text spells without their accents.

    The names of a store are read once, on the first lookup that needs them or by
    ``warm()``. *prefixes* limits a read to the names of those entity types.

    Past *deadline* a caller neither starts a read nor waits for one, and finds
    nothing. A read that has started runs to its end: a stopped one would have to
    be thrown away, and calls with a short timeout would repeat it without ever
    finishing.
    """

    def __init__(self) -> None:
        self._read: WeakKeyDictionary[
            EntityStore, dict[frozenset[str] | None, _FoldedNames]
        ] = WeakKeyDictionary()
        self._lock = threading.Lock()
        reset_in_forked_child(self)

    def _reset_after_fork(self) -> None:
        self._lock = threading.Lock()

    def warm(self, store: EntityStore) -> None:
        """Read all the names of *store*."""
        self._folded_names(store, None, None)

    def accented_names(
        self,
        store: EntityStore,
        text_norm: str,
        *,
        prefixes: frozenset[str] | None = None,
        deadline: float | None = None,
    ) -> tuple[str, ...]:
        """Return the stored accented names that *text_norm* spells without accents.

        A stored name that differs only in the form of an apostrophe or dash is
        returned too, whether it has accents or not.
        """
        straight = straighten_punctuation(text_norm)
        return tuple(
            name
            for name in self.names_alike(
                store, text_norm, prefixes=prefixes, deadline=deadline
            )
            if straighten_punctuation(name) == straight
            or not straighten_punctuation(name).isascii()
        )

    def names_alike(
        self,
        store: EntityStore,
        text_norm: str,
        *,
        prefixes: frozenset[str] | None = None,
        deadline: float | None = None,
    ) -> tuple[str, ...]:
        """Return the stored names that equal *text_norm* once both are folded.

        Unlike ``accented_names()``, this includes names stored without accents
        that *text_norm* has.
        """
        folded = fold_to_keyboard(text_norm)
        if folded is None:
            return ()
        names = self._folded_names(store, prefixes, deadline).names_for(folded)
        # The folded names leave out those that are ASCII as stored.
        if folded != text_norm and folded.isascii() and store.lookup_name_exact(folded):
            return (folded, *names)
        return names

    def _folded_names(
        self,
        store: EntityStore,
        prefixes: frozenset[str] | None,
        deadline: float | None,
    ) -> _FoldedNames:
        built = self._built_names(store, prefixes)
        if built is not None:
            return built
        remaining = -1 if deadline is None else deadline - time.monotonic()
        if deadline is not None and remaining <= 0:
            return _FoldedNames()
        lock = self._lock
        if not lock.acquire(timeout=remaining):
            return _FoldedNames()
        try:
            built = self._built_names(store, prefixes)
            if built is None:
                built = _read_folded_names(store, prefixes)
                self._read.setdefault(store, {})[prefixes] = built
            return built
        finally:
            lock.release()

    def _built_names(
        self, store: EntityStore, prefixes: frozenset[str] | None
    ) -> _FoldedNames | None:
        scopes = self._read.get(store, {})
        # The full set also serves a narrower scope, whose other owners are
        # filtered out with the rest of the evidence.
        return scopes.get(None, scopes.get(prefixes))


def _read_folded_names(
    store: EntityStore, prefixes: frozenset[str] | None
) -> _FoldedNames:
    """Group the accented names of *store* by their unaccented spelling."""
    try:
        accented = {
            row[0]
            for row in store.iter_names(entity_type_prefixes=prefixes)
            if not row[0].isascii()
        }
    except NotImplementedError:
        # A custom store does not have to list its names.
        return _FoldedNames()
    return _FoldedNames(accented)


class NameEvidence(Protocol):
    """Builds a pack's evidence for the owners of stored names."""

    def __call__(
        self, ctx: GenerationContext, names: Sequence[str], *, source_name: str
    ) -> list[CandidateEvidence]: ...


class FoldedNameSource(CandidateSource):
    """Find the owners of an accented name that was typed without its accents.

    For a mention that ``parse()`` found, the detector supplies the stored names.
    Otherwise they are looked up in the store, unless an eligible entity has the
    text as typed for its name. The matches are spelling corrections, except when
    only the form of an apostrophe or dash differs.
    """

    tier = MatchTier.EXACT_NAME
    _links_detected_names = True

    def __init__(self, *, name: str, evidence_for_names: NameEvidence) -> None:
        """Create a folded-name source.

        Args:
            name: Unique name for this source (e.g. ``"org_folded_exact_name"``)
            evidence_for_names: The pack's evidence for the owners of stored names
        """
        self._name = name
        self._evidence_for_names = evidence_for_names
        self._names = AccentedNames()

    @property
    @override
    def name(self) -> str:
        return self._name

    @override
    def _warm_from(self, store: EntityStore) -> None:
        self._names.warm(store)

    @override
    def should_skip(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Skip when the text as typed is a code, name or acronym."""
        return any(
            item.match_tier in LITERAL_TIERS
            for items in found.values()
            for item in items
        )

    @override
    def should_stop(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Stop on any hit: a name that only lacks accents beats other corrections."""
        return True

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        names = ctx._detected_names or self._stored_spellings(ctx, ctx.text_norm)
        if not names:
            return []
        return self._evidence_for_names(ctx, names, source_name=self.name)

    def _stored_spellings(self, ctx: GenerationContext, text: str) -> tuple[str, ...]:
        if len(text) < _SHORTEST_NAME:
            return ()
        names = self._names.accented_names(ctx.store, text, deadline=ctx.deadline)
        if names and ctx.retain_eligible(ctx.store.lookup_name_exact(text)):
            return ()
        return names
