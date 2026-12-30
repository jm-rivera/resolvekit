"""Exact name lookup for queries typed without their accents."""

from collections.abc import Mapping, Sequence
from typing import override

from resolvekit._core.engine import CandidateSource
from resolvekit._core.engine.tier_utils import SPELLING_EDITS_SIGNAL
from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.model import CandidateEvidence, GenerationContext, MatchTier
from resolvekit._core.store import EntityStore
from resolvekit._core.util.normalization import fold_to_keyboard
from resolvekit._packs._places import small_place_scope
from resolvekit._packs.geo.sources._short_input import (
    _SHORT_ALPHA_MAX_LEN,
    stops_source,
)
from resolvekit._packs.geo.sources.exact_name import (
    evidence_for_names,
    names_short_place,
)
from resolvekit._shared.sources.folded_name import AccentedNames

FOLDED_NAME_SOURCE = "geo_folded_exact_name"
_COUNTRY = "geo.country"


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
        self._names = AccentedNames()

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
        self._names.warm(store)

    @override
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        if (
            not ctx._detected_names
            and not names_short_place(ctx)
            and stops_source(ctx, self.name)
        ):
            return []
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
        folded = fold_to_keyboard(ctx.text_norm)
        if folded is None:
            return ()
        # Short unaccented texts read as codes: CAD is not Çad.
        if not names_short_place(ctx) and len(folded) <= _SHORT_ALPHA_MAX_LEN:
            return ()
        if ctx.retain_eligible(ctx.store.lookup_name_exact(ctx.text_norm)):
            return ()
        return self.accented_names(ctx, ctx.text_norm)

    def accented_names(
        self, ctx: GenerationContext, text_norm: str, *, all_types: bool = False
    ) -> tuple[str, ...]:
        """Return the stored accented names that *text_norm* spells without accents.

        *ctx* supplies the store, the entity types that need listing and the
        deadline. Owners outside the caller's scope are not removed. A query
        limited to the small types may miss the names of other types, unless
        *all_types* is set.
        """
        return self._names.accented_names(
            ctx.store,
            text_norm,
            prefixes=_types_to_list(ctx, all_types=all_types),
            deadline=ctx.deadline,
        )

    def names_alike(
        self, ctx: GenerationContext, text_norm: str, *, all_types: bool = False
    ) -> tuple[str, ...]:
        """Return the stored names that equal *text_norm* once both are folded.

        Unlike ``accented_names()``, this includes names stored without accents
        that *text_norm* has. The arguments are the same.
        """
        return self._names.names_alike(
            ctx.store,
            text_norm,
            prefixes=_types_to_list(ctx, all_types=all_types),
            deadline=ctx.deadline,
        )


def _types_to_list(ctx: GenerationContext, *, all_types: bool) -> frozenset[str] | None:
    return None if all_types else small_place_scope(ctx.context.entity_types)
