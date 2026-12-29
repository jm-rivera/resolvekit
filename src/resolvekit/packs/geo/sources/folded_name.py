"""Exact name lookup for queries typed without their accents."""

import threading
import time
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import override
from weakref import WeakKeyDictionary

from resolvekit.core.engine import CandidateSource
from resolvekit.core.engine.tier_utils import SPELLING_EDITS_SIGNAL
from resolvekit.core.explain.helpers import emit_candidate_evidence
from resolvekit.core.model import CandidateEvidence, GenerationContext, MatchTier
from resolvekit.core.store import EntityStore
from resolvekit.core.util.fork import reset_in_forked_child
from resolvekit.core.util.normalization import (
    fold_to_ascii,
    straighten_punctuation,
)
from resolvekit.core.util.string_table import PackedStrings, StringTable
from resolvekit.packs.geo.sources._short_input import (
    _SHORT_ALPHA_MAX_LEN,
    short_input_blocked,
)
from resolvekit.packs.geo.sources.exact_name import (
    evidence_for_names,
    names_short_place,
)
from resolvekit.packs.geo.sources.symspell import (
    _SMALL_ENTITY_TYPE_PREFIXES,
    _is_small_only_entity_types,
)

FOLDED_NAME_SOURCE = "geo_folded_exact_name"
_COUNTRY = "geo.country"


class _FoldedNames:
    """The accented names that each unaccented spelling stands for."""

    def __init__(self, accented: Collection[str] = ()) -> None:
        self._names = PackedStrings()

        def spellings() -> Iterator[str]:
            for name in sorted(accented):
                spelling = fold_to_ascii(name)
                if spelling is not None:
                    self._names.append(name)
                    yield spelling

        # The spelling of each name, under the same number.
        self._spellings = StringTable(spellings())

    def names_for(self, spelling: str) -> tuple[str, ...]:
        return tuple(self._names.at(self._spellings.find(spelling)))


class GeoFoldedNameSource(CandidateSource):
    """Find accented names that equal the query once both lose their accents.

    It answers only when no eligible name equals the query as typed. Its
    matches are spelling corrections, so they rank below literal ones.

    A small place can have a name that is one typing error from a country's:
    "Cermany" is Čermany without its accent and Germany with one wrong letter.
    When no country has the accented name, the countries one edit away from the
    query are returned too.

    For a mention that ``parse()`` found, the detector supplies the accented names.
    Otherwise the names are read from the store by ``_warm_from()``, or on the first query
    that needs them. A query limited to countries, admin1 and the other small
    types then reads only those, unless it names a country behind a phrase such as
    "republic of", which needs them all (see ``GeoOptionalPhraseSource``).

    Args:
        typos: Typo correction over an index that holds the country names.
    """

    tier = MatchTier.EXACT_NAME
    _links_detected_names = True

    def __init__(self, *, typos: CandidateSource | None = None) -> None:
        self._typos = typos
        self._names: WeakKeyDictionary[
            EntityStore, dict[frozenset[str] | None, _FoldedNames]
        ] = WeakKeyDictionary()
        self._lock = threading.Lock()
        reset_in_forked_child(self)

    def _reset_after_fork(self) -> None:
        self._lock = threading.Lock()

    @property
    @override
    def name(self) -> str:
        return FOLDED_NAME_SOURCE

    @override
    def should_stop(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Stop on any hit: a name that only lacks accents beats other corrections.

        The source itself adds the one exception, a country one edit away.
        """
        return True

    @override
    def _warm_from(self, store: EntityStore) -> None:
        self._folded_names(store, None)

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        names = self._stored_spellings(ctx)
        if not names:
            emit_candidate_evidence(ctx.trace, self.name, (), query=ctx.text_norm)
            return []
        evidence = evidence_for_names(ctx, names, source_name=self.name)
        if evidence:
            evidence += self._countries_one_edit_away(ctx, evidence)
        return evidence

    def _countries_one_edit_away(
        self, ctx: GenerationContext, found: list[CandidateEvidence]
    ) -> list[CandidateEvidence]:
        if self._typos is None:
            return []
        types = ctx.store.entity_types_by_id({item.entity_id for item in found})
        if _COUNTRY in types.values():
            return []
        near = [
            item
            for item in self._typos.generate(ctx)
            if item.match_tier is MatchTier.EXACT_NAME
            and item.signals.get(SPELLING_EDITS_SIGNAL) == 1
        ]
        types = ctx.store.entity_types_by_id({item.entity_id for item in near})
        return [item for item in near if types.get(item.entity_id) == _COUNTRY]

    def _stored_spellings(self, ctx: GenerationContext) -> tuple[str, ...]:
        if ctx._detected_names:
            return ctx._detected_names
        folded = fold_to_ascii(ctx.text_norm)
        if folded is None:
            return ()
        # Short unaccented texts read as codes: CAD is not Çad.
        if not names_short_place(ctx) and (
            len(folded) <= _SHORT_ALPHA_MAX_LEN
            or short_input_blocked(ctx.query.raw_text, ctx.text_norm, ctx.context)
        ):
            return ()
        if ctx.retain_eligible(ctx.store.lookup_name_exact(ctx.text_norm)):
            return ()
        return self.accented_names(ctx, ctx.text_norm)

    def accented_names(
        self, ctx: GenerationContext, text_norm: str, *, all_types: bool = False
    ) -> tuple[str, ...]:
        """Return the stored accented names that *text_norm* spells without accents.

        A stored name that differs only in the form of an apostrophe or dash is
        returned too, whether it has accents or not.

        *ctx* supplies the store, the entity types that need listing and the
        deadline. Owners outside the caller's scope are not removed. A query
        limited to the small types may miss the names of other types, unless
        *all_types* is set.
        """
        straight = straighten_punctuation(text_norm)
        return tuple(
            name
            for name in self.names_alike(ctx, text_norm, all_types=all_types)
            if straighten_punctuation(name) == straight
            or not straighten_punctuation(name).isascii()
        )

    def names_alike(
        self, ctx: GenerationContext, text_norm: str, *, all_types: bool = False
    ) -> tuple[str, ...]:
        """Return the stored names that equal *text_norm* once both are folded.

        Unlike ``accented_names()``, this includes names stored without accents
        that *text_norm* has. The arguments are the same.
        """
        folded = fold_to_ascii(text_norm)
        if folded is None:
            return ()
        prefixes = (
            _SMALL_ENTITY_TYPE_PREFIXES
            if not all_types and _is_small_only_entity_types(ctx.context.entity_types)
            else None
        )
        names = self._folded_names(ctx.store, prefixes, ctx.deadline).names_for(folded)
        # The folded names leave out those that are ASCII as stored.
        if folded != text_norm and ctx.store.lookup_name_exact(folded):
            return (folded, *names)
        return names

    def _folded_names(
        self,
        store: EntityStore,
        prefixes: frozenset[str] | None,
        deadline: float | None = None,
    ) -> _FoldedNames:
        """Return the folded names of *store*, read on first use.

        Past *deadline* a caller neither starts a read nor waits for one. A read
        that has started runs to its end: a stopped one would have to be thrown
        away, and calls with a short timeout would repeat it without ever
        finishing.
        """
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
                self._names.setdefault(store, {})[prefixes] = built
            return built
        finally:
            lock.release()

    def _built_names(
        self, store: EntityStore, prefixes: frozenset[str] | None
    ) -> _FoldedNames | None:
        scopes = self._names.get(store, {})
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
