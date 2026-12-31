"""Store-backed brute-force fuzzy retrieval source.

Runs RapidFuzz ``partial_ratio`` over the store's name list, as ``suggest()``
does. It needs no prebuilt dictionary, unlike the SymSpell-backed
``FuzzyRetrievalSource``, so it suits packs built in code
(``Resolver.from_records``, ``domain="custom"``).

``should_skip()`` leaves it out when exactly one entity already has the query as
its name.

The short-input guard is domain-agnostic, with no entity-type hints or ISO-code
unlocking.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Iterable, Mapping, Sequence, Set
from typing import Any, override

from rapidfuzz.distance import OSA

from resolvekit._core._retrieval_health import record_retrieval_failure
from resolvekit._core.engine import CandidateSource
from resolvekit._core.engine.suggest_rank import (
    FUZZY_AUTO_MAX_NAMES,
    collect_fuzzy_names,
    fuzzy_candidates,
)
from resolvekit._core.engine.tier_utils import (
    NO_MISSPELT_WORD_SIGNAL,
    SPELLING_EDITS_SIGNAL,
    one_entity_named,
)
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
)
from resolvekit._core.util.normalization import without_accents
from resolvekit._shared.sources.short_input import (
    emit_short_input,
    is_degenerate_token,
    is_punctuation_noise,
    is_single_letter,
)

logger = logging.getLogger(__name__)

_WORD = re.compile(r"\w+")


_MIN_QUERY_LENGTH = 3

_MAX_CANDIDATES = 25


def _words_of(texts: Iterable[str]) -> frozenset[str]:
    return frozenset(word for text in texts for word in _WORD.findall(text))


def _has_no_misspelt_word(text: str, known: Set[str]) -> bool:
    """Whether each word of *text* is one of *known* or a label such as "1b"."""
    return all(
        word in known or any(map(str.isdigit, word)) for word in _WORD.findall(text)
    )


def _wrong_letters(text: str, name: str) -> int:
    """Return how many letters of *text* must change for it to mean *name*.

    *text* may be the whole name, some of its words, or the name among other
    words. The count is for the reading that needs the fewest changes, and is zero
    when every word is spelt as in the name. A missing or extra accent does not
    add to the count, but it is one when nothing else is wrong, so that the match
    is still marked as a correction.
    """
    edits = _fewest_edits(without_accents(text), without_accents(name))
    return edits or min(_fewest_edits(text, name), 1)


def _fewest_edits(text: str, name: str) -> int:
    typed, named = text.split(), name.split()
    return min(
        OSA.distance(text, name),
        _edits_to_words(typed, named),
        _edits_to_words(named, typed),
    )


def _edits_to_words(words: list[str], targets: list[str]) -> int:
    """Return the edits that turn each of *words* into the closest of *targets*."""
    return sum(min(OSA.distance(word, target) for target in targets) for word in words)


class FuzzyRetrievalBruteSource(CandidateSource):
    """Store-backed generating fuzzy source using brute-force RapidFuzz.

    Builds the name list once, on the first ``generate()`` call, because
    ``CandidateSource.warm()`` receives no store. The store is treated as
    immutable for the resolver's lifetime, so the list is never invalidated.

    A store with more than ``FUZZY_AUTO_MAX_NAMES`` names is searched only when
    the query is limited to given entities, as in ``snap()``.
    """

    tier = MatchTier.FUZZY

    def __init__(self, *, name: str) -> None:
        """Create a brute-force fuzzy source.

        Args:
            name: Unique name for this source (e.g. ``"custom_fuzzy_retrieval"``).
        """
        self._name = name

        self._names_cache: list[tuple[str, str, str, str]] | None = None
        self._choices_cache: list[str] | None = None
        self._words_cache: frozenset[str] = frozenset()

        self._build_lock = threading.Lock()
        self._built = False

    @property
    def name(self) -> str:
        return self._name

    @override
    def should_skip(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        return one_entity_named(found)

    def _ensure_built(self, store: Any) -> None:
        """Build name and choices caches if not already built.

        Never raises. A failed build is retried on the next call.
        """
        if self._built:
            return
        with self._build_lock:
            if self._built:
                return
            try:
                names = collect_fuzzy_names(
                    store.iter_suggest_names(), FUZZY_AUTO_MAX_NAMES
                )
                if names is not None:
                    self._names_cache = names
                    self._words_cache = _words_of(row[0] for row in names)
                    self._choices_cache = [row[0] for row in names]
            except ResolverClosedError:
                raise
            except Exception as exc:
                record_retrieval_failure(error=exc)
                logger.debug(
                    "FuzzyRetrievalBruteSource '%s': iter_suggest_names failed: %s",
                    self._name,
                    exc,
                )
                return
            self._built = True

    def warm(self) -> None:
        """Do nothing, because ``warm()`` receives no store.

        A subclass that has the store can call ``_ensure_built(store)``.
        """

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        """Generate FUZZY-tier evidence via brute-force RapidFuzz.

        Returns ``[]`` (never raises) on any internal failure.
        """
        try:
            return self._generate_inner(ctx)
        except ResolverClosedError:
            raise
        except Exception as exc:
            record_retrieval_failure(error=exc)
            logger.debug(
                "FuzzyRetrievalBruteSource '%s': unexpected error for query '%s': %s",
                self._name,
                ctx.text_norm,
                exc,
            )
            emit_candidate_evidence(
                ctx.trace,
                self._name,
                (),
                query=ctx.text_norm,
                reason="error",
            )
            return []

    def _generate_inner(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
            return []

        query_norm = ctx.text_norm

        if (
            len(query_norm) < _MIN_QUERY_LENGTH
            or is_degenerate_token(query_norm)
            or is_single_letter(query_norm)
            or is_punctuation_noise(query_norm)
        ):
            emit_short_input(ctx, self.name)
            return []

        # Scope the input to RapidFuzz before its row limit. Do not retain a
        # query-specific name pool in the shared index.
        if ctx.allowed_entity_ids is not None:
            records = ctx.store.bulk_get_entities(sorted(ctx.allowed_entity_ids))
            names = [
                (
                    name.value_norm,
                    record.entity_id,
                    name.kind,
                    name.value,
                )
                for record in records.values()
                for name in record.names
            ]
            choices = [row[0] for row in names]
            words = _words_of(choices)
        else:
            self._ensure_built(ctx.store)
            names = self._names_cache
            choices = self._choices_cache
            words = self._words_cache
        if names is None or choices is None:
            # A completed build with no cached list exceeded the size cap.
            emit_candidate_evidence(
                ctx.trace,
                self._name,
                (),
                query=query_norm,
                reason="cap_exceeded" if self._built else "no_names",
            )
            return []

        raw = fuzzy_candidates(
            query_norm,
            names,
            top_k=_MAX_CANDIDATES,
            choices=choices,
            scope=ctx if ctx.has_retrieval_scope else None,
        )

        if not raw:
            emit_candidate_evidence(
                ctx.trace,
                self._name,
                (),
                query=query_norm,
            )
            return []

        # Keep the best hit per entity: fewest typos, then highest match_score.
        best: dict[str, Any] = {}
        for cand in raw:
            eid = cand.entity_id
            if eid not in best:
                best[eid] = cand
            else:
                prev = best[eid]
                if (cand.typo_count, -(cand.match_score or 0.0)) < (
                    prev.typo_count,
                    -(prev.match_score or 0.0),
                ):
                    best[eid] = cand

        no_misspelt = float(_has_no_misspelt_word(query_norm, words))
        evidence: list[CandidateEvidence] = []
        for rank, cand in enumerate(best.values(), start=1):
            evidence.append(
                CandidateEvidence(
                    entity_id=cand.entity_id,
                    source_name=self._name,
                    raw_score=(cand.match_score or 0.0) / 100.0,
                    rank=rank,
                    matched_field="fuzzy_retrieval",
                    matched_value=cand.matched_value,
                    signals={
                        SPELLING_EDITS_SIGNAL: float(
                            _wrong_letters(query_norm, cand.matched_value_norm)
                        ),
                        NO_MISSPELT_WORD_SIGNAL: no_misspelt,
                    },
                    match_tier=self.tier,
                )
            )

        emit_candidate_evidence(
            ctx.trace,
            self._name,
            evidence,
            query=query_norm,
        )

        return evidence
