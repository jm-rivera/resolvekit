"""Resolve a text with one matcher over the names of every pack."""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache, partial
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Final

from resolvekit._core.engine.enrichment import derive_parent_context, first_found
from resolvekit._core.engine.interfaces import PipelineResult
from resolvekit._core.engine.settle import Owner, StoredText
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
    COUNTRY_TYPE,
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
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
    ScoreSummary,
)
from resolvekit._core.model.result import Cause
from resolvekit._core.store import EntityStore, SQLiteEntityStore
from resolvekit._core.store.merging import MergingCompositeStore
from resolvekit._core.util.iso_codes import iso2_to_iso3, iso_code_of

if TYPE_CHECKING:
    from resolvekit._core.engine.runner import PackRunner

logger = logging.getLogger(__name__)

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
    if user is None:
        return set()
    return {(row[1], row[-1]) for row in user.iter_names(with_name_meta=True)}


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


@dataclass(frozen=True, slots=True)
class Search:
    """A text, and what to search for it in each pack.

    Attributes:
        query: The query as the call gave it.
        text: The text to read as a name.
        context: What the call asks for.
        queries: The query as each pack normalizes it.
        code_queries: The same for each text that can be a code, the closest first.
        contexts: What the call asks for in each pack.
        shown: The only records of a pack that the call searches, or None for all.
        deadline: The monotonic time at which the search stops.
        trace: Receives what the filters removed.
    """

    query: Query
    text: str
    context: ResolutionContext
    queries: Mapping[str, Query]
    code_queries: Mapping[str, Sequence[Query]]
    contexts: Mapping[str, ResolutionContext]
    shown: Mapping[str, frozenset[str] | None]
    deadline: float | None
    trace: TraceSink


class NameMatching:
    """Runs the matcher for a resolver and describes what it decides."""

    def __init__(
        self,
        stores: Mapping[str, EntityStore],
        runners: Mapping[str, PackRunner],
        get_entity: Callable[[str], EntityRecord | None],
    ) -> None:
        self._stores = stores
        self._runners = runners
        self._get_entity = get_entity
        self._built: NameMatcher | None = None
        self._logged: set[str] = set()

    def warm(self) -> None:
        """Build the index now."""
        self._matcher()

    def _matcher(self) -> tuple[NameMatcher, dict[str, Exception]]:
        """Return the matcher, and the error of each pack that it lacks."""
        if self._built is not None:
            return self._built, {}
        names = _bundled_country_names()
        segments: list[tuple[str, Segment]] = []
        failed: dict[str, Exception] = {}
        for pack_id, store in self._stores.items():
            found = self._read_pack(pack_id, partial(_segments_of, store, names))
            if isinstance(found, Exception):
                failed[pack_id] = found
            else:
                segments += ((pack_id, one) for one in found)
        if not any(COUNTRY_TYPE in segment.types for _, segment in segments):
            countries = _bundled_countries()
            segments.append(
                ("", build_segment(countries, read=lambda ids: {}, country_names=names))
            )
        matcher = NameMatcher(Catalogue(segments))
        if not failed:
            self._built = matcher
        return matcher, failed

    def _read_pack[T](self, pack_id: str, read: Callable[[], T]) -> T | Exception:
        """Return what *read* returns, or the error that it raises.

        The log has the traceback of the first error of a pack. The error itself has
        none, because its frames would keep the resolver alive.
        """
        try:
            return read()
        except ResolverClosedError:
            raise
        except Exception as error:
            if pack_id not in self._logged:
                self._logged.add(pack_id)
                logger.warning("Could not read domain %r", pack_id, exc_info=True)
            Cause(error)  # drops the traceback
            return error

    def resolve(
        self, search: Search, *, whole_only: bool = False, most: int = 0
    ) -> tuple[PipelineResult, dict[str, Exception]]:
        """Decide what the text of *search* names.

        With *whole_only*, only a whole name or a code matches. With *most*, the
        candidates are that many of the closest records, and nothing is decided.

        Returns the answer and the error of each pack that could not be read.
        """
        matcher, failed = self._matcher()
        codes = self._codes(search, failed)
        scope = self._scope(search, failed.keys(), whole_only=whole_only)
        if most:
            closest = matcher.rank(search.text, scope, codes, most=most)
            return PipelineResult(
                result=ResolutionResult(status=ResolutionStatus.NO_MATCH),
                candidates=[self._candidate(match, search.query) for match in closest],
            ), failed
        decision = matcher.find(search.text, scope, codes)
        return self._describe(decision, search), failed

    def owners(self, search: Search) -> StoredText:
        """Return every record that has the text as its name or code.

        Raises:
            Exception: What the first pack that could not be read failed with.
        """
        matcher, failed = self._matcher()
        codes = self._codes(search, failed)
        for error in failed.values():
            raise error
        found = matcher.owners(search.text, self._scope(search), codes)
        kept = [match for match in found if match.refusal is not Refusal.OUT_OF_SCOPE]
        return StoredText(
            tuple(Owner(m.pack_id, m.entity_id, _tier(m)) for m in kept),
            hidden_code=not kept
            and any(match.code_system is not None for match in found),
        )

    def is_foreign_body(
        self, pack_id: str, entity_id: str, context: ResolutionContext
    ) -> bool:
        """Whether the entity is a body of another country than *context* names."""
        matcher, _ = self._matcher()
        country = matcher.country_of_body(pack_id, entity_id)
        return country is not None and country not in _countries_of(context)

    def _scope(
        self,
        search: Search,
        without: Collection[str] = (),
        *,
        whole_only: bool = False,
    ) -> Scope:
        context = search.context

        def exists(pack_id: str, ids: list[str]) -> list[str]:
            only = search.shown.get(pack_id)
            return ids if only is None else [eid for eid in ids if eid in only]

        def admits(pack_id: str, ids: list[str]) -> list[str]:
            return self._runners[pack_id].retain(
                search.contexts[pack_id],
                ids,
                deadline=search.deadline,
                trace=search.trace,
            )

        def successor(pack_id: str, entity_id: str) -> str:
            store = self._stores[pack_id]
            return follow_successors([entity_id], store=store, as_of=context.as_of)[0]

        methods = [self._runners[pack_id].pack.methods for pack_id in search.queries]
        return Scope(
            packs=frozenset(search.queries) - frozenset(without),
            country=_iso3(context.country) if context.country else None,
            countries=_countries_of(context),
            parents=frozenset(context.parent_ids or ()),
            exists=exists
            if any(only is not None for only in search.shown.values())
            else None,
            admits=admits,
            successor=successor if context.as_of else None,
            corrects=any(one.spelling for one in methods) and not whole_only,
            completes=any(one.parts for one in methods) and not whole_only,
            folds=any(one.spelling for one in methods),
            deadline=search.deadline,
        )

    def _codes(self, search: Search, failed: dict[str, Exception]) -> list[CodeHit]:
        """Look the text up as a code. A pack that fails is added to *failed*."""
        hits: list[CodeHit] = []
        asked = [(p, one) for p, each in search.code_queries.items() for one in each]
        for pack_id, query in asked:
            if any(hit.pack_id == pack_id for hit in hits):
                continue
            owners = self._read_pack(
                pack_id,
                partial(
                    self._runners[pack_id].codes,
                    query,
                    search.contexts[pack_id],
                    trace=search.trace,
                ),
            )
            if isinstance(owners, Exception):
                failed.setdefault(pack_id, owners)
                continue
            behind_article = not search.query.raw_text.startswith(query.raw_text)
            hits += (
                CodeHit(pack_id, owner.entity_id, owner.system, behind_article)
                for owner in owners
            )
        return hits

    def _describe(self, decision: Decision, search: Search) -> PipelineResult:
        packs = list(search.queries)
        only_pack = packs[0] if len(packs) == 1 else None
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
        candidates = [self._candidate(match, search.query) for match in matches]
        best, first = matches[0], candidates[0]
        found_in = {match.pack_id for match in matches}
        resolved = bool(decision.matches) and alone
        status, reason = (
            (ResolutionStatus.RESOLVED, _REASON_OF_TIER[_tier(best)])
            if resolved
            else (ResolutionStatus.AMBIGUOUS, _why_ambiguous(decision))
            if decision.matches
            else (ResolutionStatus.NO_MATCH, _why_refused(best))
        )
        summaries = [
            self._summary(
                match, candidate, with_parent=status is ResolutionStatus.AMBIGUOUS
            )
            for match, candidate in zip(
                matches[:MAX_RESULT_CANDIDATES], candidates, strict=False
            )
        ]
        result = ResolutionResult(
            status=status,
            entity_id=first.entity_id if resolved else None,
            score=first.scores.calibrated_score if resolved else None,
            pack_id=best.pack_id if resolved or len(found_in) == 1 else None,
            match_tier=_tier(best),
            is_spelling_correction=_is_corrected(best),
            reasons=(reason,),
            candidates=tuple(summaries),
        )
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
        if decision.matches:
            result._corrected_names = tuple(
                summary
                for match, summary in zip(matches, summaries, strict=False)
                if match.corrections and not match.is_partial
            )
        result._is_partial = resolved and best.is_partial
        result._names_own_record = any(match.is_own for match in matches)
        result._candidate_preview_complete = len(matches) <= MAX_RESULT_CANDIDATES
        result._calibrated_scores = tuple(
            (match.pack_id, match.entity_id, candidate.scores.calibrated_score)
            for match, candidate in zip(matches, candidates, strict=True)
            if self._runners[match.pack_id].pack.calibrator is not None
        )
        if best.country_named:
            result._named_after = f"country/{best.country_named}"
        if as_of := search.context.as_of:
            result._out_of_date = tuple(
                note
                for match in decision.near
                if match.refusal is Refusal.OUT_OF_SCOPE
                and (record := self._stores[match.pack_id].get_entity(match.entity_id))
                and (note := dates_note(record, as_of))
            )
        return PipelineResult(
            result=result, candidates=candidates, pack_id=result.pack_id
        )

    def _summary(
        self, match: Match, candidate: Candidate, *, with_parent: bool
    ) -> CandidateSummary:
        """Describe a candidate, with what tells it from others of its name."""
        summary = build_candidate_summary(candidate)
        record = self._stores[match.pack_id].get_entity(match.entity_id)
        update: dict[str, object] = {"pack_id": match.pack_id}
        if record is not None:
            update["canonical_name"] = record.canonical_name
            update["entity_type"] = record.entity_type
            if with_parent:
                # An organization can belong to a country, which another pack holds.
                find = first_found(
                    self._stores[match.pack_id].get_entity, self._get_entity
                )
                update["parent_name"], update["parent_country"] = derive_parent_context(
                    record, find
                )
        return summary.model_copy(update=update)

    def _candidate(self, match: Match, query: Query) -> Candidate:
        tier, score = _tier(match), _score(match)
        calibrator = self._runners[match.pack_id].pack.calibrator
        evidence = CandidateEvidence(
            entity_id=match.entity_id,
            source_name=tier.value,
            raw_score=score,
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
        fitted = (
            score
            if calibrator is None
            else min(
                max(calibrator.predict(score, query_len=len(query.raw_text)), 0.0), 1.0
            )
        )
        candidate = Candidate(
            entity_id=match.entity_id,
            sources=[evidence],
            scores=ScoreSummary(raw_score=score, calibrated_score=fitted),
        )
        candidate._set_origin_pack_id(match.pack_id)
        ruled_out = _TEXT_OF_REFUSAL.get(match.refusal) if match.refusal else None
        candidate._set_notes((*match.notes, *([ruled_out] if ruled_out else ())))
        return candidate


def _countries_of(context: ResolutionContext) -> frozenset[str]:
    """Return the ISO codes of the countries that a call names."""
    named = {_iso3(context.country)} if context.country else set()
    return frozenset(
        named.union(
            parent.removeprefix("country/")
            for parent in context.parent_ids or ()
            if parent.startswith("country/")
        )
    )


def _why_ambiguous(decision: Decision) -> ReasonCode:
    if decision.needs_country:
        return ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY
    several = len({match.pack_id for match in decision.matches}) > 1
    if decision.matches[0].is_exact:
        return (
            ReasonCode.AMBIGUOUS_DOMAIN_COLLISION
            if several
            else ReasonCode.AMBIGUOUS_MULTIPLE_EXACT
        )
    return (
        ReasonCode.AMBIGUOUS_LOW_GAP
        if several
        else ReasonCode.AMBIGUOUS_SIBLING_ENTITIES
    )


def _why_refused(match: Match) -> ReasonCode:
    refusal = match.refusal or Refusal.TOO_DIFFERENT
    if refusal is Refusal.NAME_OF_ITS_OWN and not match.corrections:
        return ReasonCode.PARTIAL_NAME
    return _REASON_OF_REFUSAL.get(refusal, ReasonCode.PARTIAL_NAME)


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
