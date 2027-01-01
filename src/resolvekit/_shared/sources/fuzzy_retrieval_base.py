"""Fuzzy retrieval source using per-word SymSpell correction.

Corrects individual words in the query using SymSpell, then looks up the
corrected phrase in the store. Unlike FuzzySource (which reranks existing
candidates), this source retrieves candidates independently.
"""

import logging
import time
from collections.abc import Mapping, Sequence
from typing import override

from rapidfuzz import fuzz
from rapidfuzz.distance import OSA

from resolvekit._core._retrieval_health import record_retrieval_failure
from resolvekit._core.engine.name_lookup import without_replaced_names
from resolvekit._core.engine.tier_utils import (
    SPELLING_EDITS_SIGNAL,
    one_entity_named,
    only_lacks_letters,
)
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
)
from resolvekit._core.store import EntityStore
from resolvekit._shared.sources.fts_base import retrieve_fulltext
from resolvekit._shared.sources.short_input import emit_short_input
from resolvekit._shared.sources.symspell_base import (
    SymSpellSource,
    _load_symspell_verbosity,
    changes_region,
    corrects_to_abbreviation,
    is_scoped,
    max_correction_distance,
)

logger = logging.getLogger(__name__)


class FuzzyRetrievalSource(SymSpellSource):
    """Fuzzy retrieval source using per-word SymSpell correction.

    Corrects individual words in the query using SymSpell, then looks up
    the corrected phrase in the store. Inherits dictionary loading from
    SymSpellSource but overrides generate() with word-level correction.
    """

    tier = MatchTier.FUZZY

    def __init__(
        self,
        name: str,
        domain: str,
        dictionary_path: str | None = None,
        name_kinds: set[str] | None = None,
    ) -> None:
        super().__init__(
            name=name,
            domain=domain,
            dictionary_path=dictionary_path,
            matched_field="fuzzy_retrieval",
            name_kinds=name_kinds,
        )

    @override
    def should_skip(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        return one_entity_named(found)

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        """Generate candidates by correcting words and looking up the phrase."""
        deadline = ctx.deadline
        if deadline is not None and time.monotonic() >= deadline:
            return []

        self._ensure_built()

        if self._sym_spell is None:
            emit_candidate_evidence(
                ctx.trace,
                self.name,
                (),
                query=ctx.text_norm,
                reason="no_symspell",
            )
            return []

        if len(ctx.text_norm) < self._min_query_length:
            emit_short_input(ctx, self.name)
            return []

        try:
            evidence = self._generate_with_word_correction(ctx, deadline=deadline)
        except ResolverClosedError:
            raise
        except Exception as e:
            record_retrieval_failure(error=e)
            logger.warning(
                "FuzzyRetrievalSource lookup failed for query '%s': %s",
                ctx.text_norm,
                e,
                exc_info=True,
            )
            return []

        emit_candidate_evidence(
            ctx.trace,
            self.name,
            evidence,
            query=ctx.text_norm,
        )

        return evidence

    def _generate_with_word_correction(
        self, ctx: GenerationContext, deadline: float | None = None
    ) -> list[CandidateEvidence]:
        """Correct each word individually and look up the resulting phrase.

        Deadline checks are cooperative and occur between word iterations,
        not within a single SymSpell lookup call. A blocking C-level lookup
        cannot be preempted mid-call.
        """
        verbosity = _load_symspell_verbosity()
        if verbosity is None or self._sym_spell is None:
            return []

        text_norm = ctx.text_norm
        words = text_norm.split()

        corrected_words: list[str] = []
        for word in words:
            if deadline is not None and time.monotonic() >= deadline:
                break
            suggestions = self._sym_spell.lookup(
                word,
                verbosity.CLOSEST,
                max_edit_distance=self._max_edit,
            )
            if len(words) == 1 and suggestions:
                # Two edits turn a short word into an unrelated name, unless they
                # only put back missing letters ("grmny", "taiw").
                limit = max_correction_distance(word, self._max_edit)
                suggestions = [
                    s
                    for s in suggestions
                    if s.distance <= limit or only_lacks_letters(word, s.term)
                ]
                if not suggestions:
                    return []
            if suggestions:
                corrected_words.append(suggestions[0].term)
            else:
                corrected_words.append(word)

        corrected_phrase = " ".join(corrected_words)

        # Nothing was corrected. Other sources handle the text as typed.
        if corrected_phrase == text_norm:
            return []

        evidence: list[CandidateEvidence] = []
        seen_ids: set[str] = set()
        signals = {
            SPELLING_EDITS_SIGNAL: float(OSA.distance(text_norm, corrected_phrase))
        }

        entity_ids = ctx.retain_eligible(
            self._owners(text_norm, corrected_phrase, ctx.store, scoped=is_scoped(ctx))
        )
        for entity_id in entity_ids:
            if entity_id not in seen_ids and len(evidence) < ctx.budget:
                seen_ids.add(entity_id)
                score = fuzz.ratio(text_norm, corrected_phrase) / 100.0
                evidence.append(
                    CandidateEvidence(
                        entity_id=entity_id,
                        source_name=self.name,
                        raw_score=score,
                        rank=len(evidence) + 1,
                        matched_field="fuzzy_retrieval",
                        matched_value=corrected_phrase,
                        signals=signals,
                        match_tier=self.tier,
                    )
                )

        if (
            not entity_ids
            and not corrects_to_abbreviation(text_norm, corrected_phrase)
            and not self._is_refused(text_norm, corrected_phrase, ctx.store)
        ):
            fts_results = retrieve_fulltext(ctx, corrected_phrase)
            found = [entity_id for entity_id, *_ in fts_results]
            for entity_id in without_replaced_names(
                text_norm, corrected_phrase, found, ctx.store
            ):
                if entity_id not in seen_ids and len(evidence) < ctx.budget:
                    seen_ids.add(entity_id)
                    score = fuzz.ratio(text_norm, corrected_phrase) / 100.0
                    evidence.append(
                        CandidateEvidence(
                            entity_id=entity_id,
                            source_name=self.name,
                            raw_score=score,
                            rank=len(evidence) + 1,
                            matched_field="fuzzy_retrieval",
                            matched_value=corrected_phrase,
                            signals=signals,
                            match_tier=self.tier,
                        )
                    )

        return evidence

    def _is_refused(self, text_norm: str, corrected: str, store: EntityStore) -> bool:
        """Tell whether no entity with the name *corrected* accepts the correction.

        Other names that hold it, as "ASEAN Free Trade Area" does, are then no better.
        """
        if changes_region(text_norm, corrected):
            return True
        owners = store.lookup_name_exact(corrected, name_kinds=self._name_kinds)
        return bool(owners) and not self._accepted(text_norm, corrected, owners, store)
