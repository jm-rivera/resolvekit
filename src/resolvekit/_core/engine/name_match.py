"""Resolve a text with one matcher over the names of every pack."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Final

from resolvekit._core.engine import _stages
from resolvekit._core.engine.interfaces import PipelineResult
from resolvekit._core.engine.tier_utils import (
    MAX_RESULT_CANDIDATES,
    SPELLING_EDITS_SIGNAL,
    build_candidate_summary,
)
from resolvekit._core.engine.validity import dates_note
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.explain import TraceSink
from resolvekit._core.linking.record_links import follow_successors
from resolvekit._core.matching import (
    Catalogue,
    CodeHit,
    Decision,
    Match,
    NameMatcher,
    Refusal,
    Scope,
    Segment,
    build_segment,
    country_names,
)
from resolvekit._core.model import (
    Candidate,
    CandidateEvidence,
    CandidateSummary,
    EntityRecord,
    GenerationContext,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
    ScoreSummary,
)
from resolvekit._core.store import EntityStore, SQLiteEntityStore
from resolvekit._core.store.merging import MergingCompositeStore
from resolvekit._core.util.iso_codes import iso2_to_iso3, iso_code_of

if TYPE_CHECKING:
    from resolvekit._core.engine.runner import PipelineRunner

CODE_SCORE: Final = 0.97
NAME_SCORE: Final = 0.95
# The ends of the scores of inexact names. Of those that match, 8 to 9 in 10 of the
# least alike are right on the texts of compare_matching, and 19 in 20 of the others.
_INEXACT: Final = (0.75, 0.92)
_REFUSED: Final = (0.35, 0.75)
_CACHED_FROM: Final = 200  # records; a smaller index takes less time to build
_CHUNK: Final = 5000

_REASON_OF_TIER: Final = {
    MatchTier.EXACT_CODE: ReasonCode.EXACT_CODE_MATCH,
    MatchTier.EXACT_NAME: ReasonCode.EXACT_NAME_MATCH,
    MatchTier.FTS: ReasonCode.FTS_MATCH,
    MatchTier.FUZZY: ReasonCode.FUZZY_MATCH,
}
_TEXT_OF_REFUSAL: Final = {
    Refusal.OUT_OF_SCOPE: "a filter of the call leaves it out",
    Refusal.NAME_OF_ITS_OWN: "the text can as well be another name",
    Refusal.TOO_DIFFERENT: "the text and the name differ too much",
    Refusal.OTHER_AREA: "it is in another area than the text or the call names",
    Refusal.OTHER_NAME_IN_BRACKETS: "the text in brackets is not a name of it",
    Refusal.OTHER_NUMBER: "they have different numbers",
    Refusal.OTHER_DIRECTION: "they have different directions",
    Refusal.OTHER_WORDS: "they share only some words",
    Refusal.NEEDS_COUNTRY: "bodies of other countries have this name too",
}
_UNLIKE: Final = frozenset(
    {
        Refusal.NAME_OF_ITS_OWN,
        Refusal.TOO_DIFFERENT,
        Refusal.OTHER_NUMBER,
        Refusal.OTHER_DIRECTION,
        Refusal.OTHER_WORDS,
    }
)
_REASON_OF_REFUSAL: Final = {
    Refusal.OUT_OF_SCOPE: ReasonCode.FILTERED_BY_CONSTRAINT,
    Refusal.NAME_OF_ITS_OWN: ReasonCode.WEAK_SPELLING_CORRECTION,
    Refusal.OTHER_NUMBER: ReasonCode.OTHER_NUMBER,
    Refusal.OTHER_DIRECTION: ReasonCode.OTHER_DIRECTION,
}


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
    return set() if user is None else {(row[0], row[1]) for row in user.iter_names()}


def _segment_of(store: EntityStore, names: Mapping[str, frozenset[str]]) -> Segment:
    """Return the index of a store, from the cache if the store is large."""
    ids = store.all_entity_ids()
    own = _own_names(store)

    def is_own(entity_id: str, name: str) -> bool:
        return own is None or (entity_id, name) in own

    def build() -> Segment:
        return build_segment(
            _read_records(store, ids),
            read=store.bulk_get_entities,
            country_names=names,
            own=is_own,
        )

    if len(ids) < _CACHED_FROM:
        return build()
    digest = hashlib.blake2b(os.environ.get("IV", "1").encode(), digest_size=12)
    for row in sorted(store.iter_names(with_name_meta=True)):
        digest.update(repr(row).encode())
    digest.update(repr(own and sorted(own)).encode())
    return _cached(digest.hexdigest(), _Once(build))


class _Once:
    """A function that is the same as any other, so that a cache ignores it."""

    def __init__(self, build: Callable[[], Segment]) -> None:
        self.build = build

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Once)

    def __hash__(self) -> int:
        return 0


@lru_cache(maxsize=16)
def _cached(key: str, once: _Once) -> Segment:
    root = os.environ.get("RESOLVEKIT_INDEX_CACHE")
    if root is None:
        return once.build()
    path = Path(root) / f"{key}.names"
    if not path.exists():
        part = path.with_suffix(f".{os.getpid()}")
        once.build().save(part)
        part.replace(path)
    return Segment.load(path) or once.build()


@lru_cache(maxsize=1)
def _bundled_countries() -> dict[str, EntityRecord]:
    path = files("resolvekit").joinpath("_data/geo/countries/entities.sqlite")
    store = SQLiteEntityStore(str(path), shipped=True)
    try:
        return _read_records(store, store.all_entity_ids())
    finally:
        store.close()


@lru_cache(maxsize=1)
def _bundled_country_names() -> dict[str, frozenset[str]]:
    return country_names(_bundled_countries().values())


def _overlay_segment(store: MergingCompositeStore) -> Segment:
    """Return the index of what the caller added to a pack."""
    added = store._stores[1:]
    ids = {eid for one in added for eid in one.all_entity_ids()}
    records = _read_records(store, ids)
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
        records,
        read=store.bulk_get_entities,
        country_names=_bundled_country_names(),
        names_of=names_of,
        own=lambda entity_id, name: True,
    )


def _segments_of(
    store: EntityStore, names: Mapping[str, frozenset[str]]
) -> list[Segment]:
    if isinstance(store, MergingCompositeStore):
        return [_segment_of(store._stores[0], names), _overlay_segment(store)]
    return [_segment_of(store, names)]


def _iso3(country: str) -> str:
    code = iso_code_of(country).upper()
    return code if len(code) == 3 else iso2_to_iso3(code) or code


class NameMatching:
    """Runs the matcher for a resolver and describes what it decides."""

    def __init__(
        self,
        stores: Mapping[str, EntityStore],
        runners: Mapping[str, PipelineRunner],
    ) -> None:
        self._stores = stores
        self._runners = runners
        self._built: NameMatcher | None = None

    def _matcher(self) -> tuple[NameMatcher, dict[str, Exception]]:
        """Return the matcher, and the error of each pack that it lacks."""
        if self._built is not None:
            return self._built, {}
        names = _bundled_country_names()
        segments: list[tuple[str, Segment]] = []
        failed: dict[str, Exception] = {}
        for pack_id, store in self._stores.items():
            try:
                segments += ((pack_id, one) for one in _segments_of(store, names))
            except ResolverClosedError:
                raise
            except Exception as error:
                failed[pack_id] = error
        if not any("geo.country" in segment.types for _, segment in segments):
            countries = _bundled_countries()
            segments.append(
                ("", build_segment(countries, read=lambda ids: {}, country_names=names))
            )
        matcher = NameMatcher(Catalogue(segments))
        if not failed:
            self._built = matcher
        return matcher, failed

    def resolve(
        self,
        query: Query,
        text: str,
        *,
        queries: Mapping[str, Query],
        code_queries: Mapping[str, Query],
        contexts: Mapping[str, ResolutionContext],
        shown: Mapping[str, frozenset[str] | None],
        context: ResolutionContext,
        deadline: float | None,
        trace: TraceSink,
        names_only: bool = False,
        most: int = 0,
    ) -> tuple[PipelineResult, dict[str, Exception]]:
        """Resolve *text* among the packs of *queries*.

        With *names_only*, only a whole name or code matches. With *most*, the
        candidates are that many of the closest records, and nothing is decided.

        Returns the answer and the error of each pack that could not be read.
        """

        def exists(pack_id: str, ids: list[str]) -> list[str]:
            only = shown.get(pack_id)
            return ids if only is None else [eid for eid in ids if eid in only]

        def admits(pack_id: str, ids: list[str]) -> list[str]:
            return self._runners[pack_id]._retain(
                queries[pack_id], contexts[pack_id], ids, deadline=deadline, trace=trace
            )

        def successor(pack_id: str, entity_id: str) -> str:
            store = self._stores[pack_id]
            return follow_successors([entity_id], store=store, as_of=context.as_of)[0]

        country = _iso3(context.country) if context.country else None
        countries = {country} if country else set()
        countries |= {
            parent.removeprefix("country/")
            for parent in context.parent_ids or ()
            if parent.startswith("country/")
        }
        tiers = {
            source.tier for pack in queries for source in self._runners[pack]._sources
        }
        scope = Scope(
            packs=frozenset(queries),
            country=country,
            countries=frozenset(countries),
            exists=exists if any(only is not None for only in shown.values()) else None,
            admits=admits,
            successor=successor if context.as_of else None,
            corrects=MatchTier.FUZZY in tiers and not names_only,
            completes=MatchTier.FTS in tiers and not names_only,
            folds=MatchTier.FUZZY in tiers,
            deadline=deadline,
        )
        matcher, failed = self._matcher()
        codes: list[CodeHit] = []
        for pack_id, pack_query in code_queries.items():
            try:
                codes += self._codes(
                    pack_id, pack_query, contexts[pack_id], trace, typed=query.raw_text
                )
            except ResolverClosedError:
                raise
            except Exception as error:
                failed.setdefault(pack_id, error)
        scope = replace(scope, packs=scope.packs - failed.keys())
        if most:
            closest = matcher.rank(text, scope, codes, most=most)
            candidates = [self._candidate(match, query) for match in closest]
            nothing = ResolutionResult(status=ResolutionStatus.NO_MATCH)
            return PipelineResult(result=nothing, candidates=candidates), failed
        details = self._describe(
            matcher.find(text, scope, codes),
            query,
            context,
            next(iter(queries)) if len(queries) == 1 else None,
        )
        return details, failed

    def _codes(
        self,
        pack_id: str,
        query: Query,
        context: ResolutionContext,
        trace: TraceSink,
        *,
        typed: str,
    ) -> list[CodeHit]:
        runner = self._runners[pack_id]
        ctx = GenerationContext(
            query=query,
            context=context,
            store=self._stores[pack_id],
            budget=runner._budget,
            trace=trace,
            _after_retirement=runner._view.owners_after_retirement,
        )
        return [
            CodeHit(
                pack_id,
                evidence.entity_id,
                (evidence.matched_field or "").removeprefix("code."),
                behind_article=query.raw_text != typed,
            )
            for source in runner._exact_sources()
            if source.tier is MatchTier.EXACT_CODE
            for evidence in source.generate(ctx)
        ]

    def _describe(
        self,
        decision: Decision,
        query: Query,
        context: ResolutionContext,
        only_pack: str | None,
    ) -> PipelineResult:
        matches = decision.matches or decision.near
        alone = len(matches) == 1 and not decision.needs_country
        if decision.matches and alone:
            matches = (*matches, *decision.outranked)
        if not matches:
            result = ResolutionResult(
                status=ResolutionStatus.NO_MATCH,
                reasons=(ReasonCode.NO_CANDIDATES,),
                pack_id=only_pack,
            )
            return PipelineResult(result=result, candidates=None)
        candidates = [self._candidate(match, query) for match in matches]
        best, first = matches[0], candidates[0]
        if not decision.matches:
            status = ResolutionStatus.NO_MATCH
            reason = _REASON_OF_REFUSAL.get(
                best.refusal or Refusal.TOO_DIFFERENT, ReasonCode.PARTIAL_NAME
            )
        elif alone:
            status = ResolutionStatus.RESOLVED
            reason = _REASON_OF_TIER[_tier(best)]
        else:
            status = ResolutionStatus.AMBIGUOUS
            reason = (
                ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY
                if decision.needs_country
                else ReasonCode.AMBIGUOUS_DOMAIN_COLLISION
                if best.is_exact and len({match.pack_id for match in matches}) > 1
                else ReasonCode.AMBIGUOUS_MULTIPLE_EXACT
                if best.is_exact
                else ReasonCode.AMBIGUOUS_LOW_GAP
            )
        resolved = status is ResolutionStatus.RESOLVED
        packs = list(dict.fromkeys(match.pack_id for match in matches))
        described: dict[tuple[str, str], CandidateSummary] = {}
        result = None
        for pack_id in packs:
            own = [
                candidate
                for candidate, match in zip(candidates, matches, strict=True)
                if match.pack_id == pack_id
            ][:MAX_RESULT_CANDIDATES]
            raw = ResolutionResult(
                status=status,
                entity_id=first.entity_id if resolved else None,
                score=first.scores.calibrated_score if resolved else None,
                reasons=(reason,),
                candidates=tuple(
                    build_candidate_summary(candidate) for candidate in own
                ),
            )
            found = self._runners[pack_id]._enricher.finalize_result(
                raw, own, context, None
            )
            result = result or found
            described |= {
                (pack_id, summary.entity_id): summary.model_copy(
                    update={"pack_id": pack_id}
                )
                if len(packs) > 1
                else summary
                for summary in found.candidates
            }
        assert result is not None
        listed = [
            described[match.pack_id, match.entity_id]
            for match in matches
            if (match.pack_id, match.entity_id) in described
        ][:MAX_RESULT_CANDIDATES]
        result = result.model_copy(update={"candidates": tuple(listed)})
        unlisted = matches[MAX_RESULT_CANDIDATES:] if decision.matches else ()
        if not alone:
            unlisted += decision.outranked
        result._unlisted_exact = tuple(
            CandidateSummary(
                entity_id=match.entity_id,
                pack_id=match.pack_id,
                score=_score(match),
                match_tier=_tier(match),
            )
            for match in unlisted
            if match.is_exact
        )
        if len(packs) > 1 and not resolved:
            result = result.model_copy(update={"pack_id": None})
        result._is_partial = resolved and best.is_partial
        if best.country_named:
            result._named_after = f"country/{best.country_named}"
        if context.as_of is not None:
            result._out_of_date = tuple(
                note
                for match in decision.near
                if match.refusal is Refusal.OUT_OF_SCOPE
                and (record := self._stores[match.pack_id].get_entity(match.entity_id))
                and (note := dates_note(record, context.as_of))
            )
        return PipelineResult(
            result=result,
            candidates=candidates,
            pack_id=best.pack_id if resolved or len(packs) == 1 else None,
        )

    def _candidate(self, match: Match, query: Query) -> Candidate:
        tier = _tier(match)
        evidence = CandidateEvidence(
            entity_id=match.entity_id,
            source_name=self._source_name(match.pack_id, tier),
            raw_score=_score(match),
            matched_field=f"code.{match.code_system}" if match.code_system else "name",
            matched_value=match.name,
            signals={
                SPELLING_EDITS_SIGNAL: float(
                    sum(c.distance for c in match.corrections) or 1
                )
            }
            if _is_corrected(match)
            else {},
            match_tier=tier,
        )
        (candidate,) = _stages.merge_candidates({match.entity_id: [evidence]})
        scorer = self._runners[match.pack_id]._scorer
        fitted = getattr(getattr(scorer, "_calibrator", None), "fit_n_samples", 0)
        # Temporary: the shipped curve is for the old scores.
        if scorer is not None and scorer._scores_are_probabilities and fitted != 12665:
            score = scorer.calibrate(_score(match), query, candidate)
            candidate.scores = ScoreSummary(
                raw_score=_score(match), calibrated_score=min(max(score, 0.0), 1.0)
            )
        candidate._set_origin_pack_id(match.pack_id)
        ruled_out = _TEXT_OF_REFUSAL.get(match.refusal) if match.refusal else None
        candidate._set_notes((*match.notes, *([ruled_out] if ruled_out else ())))
        return candidate

    def _source_name(self, pack_id: str, tier: MatchTier) -> str:
        """Return the name of the part of the pack's matching that finds a tier."""
        sources = self._runners[pack_id]._sources
        return next((s.name for s in sources if s.tier is tier), f"{pack_id}_{tier}")


def _is_corrected(match: Match) -> bool:
    return bool(match.corrections) or (match.is_exact and match.lacks_accents)


def _tier(match: Match) -> MatchTier:
    if match.code_system is not None:
        return MatchTier.EXACT_CODE
    if _is_corrected(match):
        return MatchTier.FUZZY
    return MatchTier.EXACT_NAME if match.is_exact else MatchTier.FTS


def _score(match: Match) -> float:
    """Return how much of the agreement is left after the differences."""
    if match.code_system is not None:
        return CODE_SCORE
    if match.is_exact and not match.lacks_accents:
        return NAME_SCORE
    if match.refusal in _UNLIKE:
        (least, most), whole = _REFUSED, match.agree + match.price
        share = match.agree / whole if whole else 0.0
    else:
        least, most = _INEXACT
        share = max(0.0, 1 - match.price / match.agree) if match.agree else 0.0
    return round(least + (most - least) * share, 4)
