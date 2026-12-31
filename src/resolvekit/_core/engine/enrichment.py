"""Result enrichment for pipeline outputs.

`ResultEnricher` holds all post-decision enrichment logic. It is constructed
once per `PipelineRunner`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from rapidfuzz.distance import OSA

from resolvekit._core.engine.name_lookup import without_replaced_names
from resolvekit._core.engine.tier_utils import (
    DEFAULT_TOP_K_RESULTS,
    ONE_EDIT_LETTERS,
    build_candidate_summary,
    derive_candidate_match_tier,
    is_spelling_correction,
    match_tier_rank,
    reported_tier,
)
from resolvekit._core.model import (
    Candidate,
    CandidateSummary,
    ConstraintRole,
    EntityRecord,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.result import LISTED_CANDIDATES
from resolvekit._core.store import EntityStore
from resolvekit._core.util.normalization import (
    NormalizationError,
    NormalizationProfile,
    TextNormalizer,
)

if TYPE_CHECKING:
    from resolvekit._core.engine.interfaces import CandidateSource

logger = logging.getLogger(__name__)

_NAMES = TextNormalizer(
    NormalizationProfile(strip_punctuation=True, strip_diacritics=True)
)

PARENT_RELATION_TYPES = frozenset(
    {"contained_in", "part_of", "member_of", "subsidiary_of"}
)


def first_found(
    *lookups: Callable[[str], EntityRecord | None] | None,
) -> Callable[[str], EntityRecord | None]:
    """Return a lookup that asks each of *lookups* in order, until one has the ID."""
    asked = [lookup for lookup in lookups if lookup is not None]

    def find(entity_id: str) -> EntityRecord | None:
        found = (lookup(entity_id) for lookup in asked)
        return next((entity for entity in found if entity is not None), None)

    return find


def _country_code(code: str) -> str:
    """Return the country of a code. A subdivision code such as "US-VT" gives "US"."""
    return code.split("-", 1)[0]


def derive_parent_context(
    entity: EntityRecord,
    get_entity: Callable[[str], EntityRecord | None] | None,
) -> tuple[str | None, str | None]:
    """Derive the ``(parent_name, parent_country)`` that tells namesakes apart.

    Follows relations through *get_entity* only when the entity carries no
    country of its own, or belongs to a government.
    """
    # Country records carry iso2. Cities and regions hold their country in the
    # country_code field.
    if entity.iso2 is not None:
        parent_country: str | None = _country_code(entity.iso2)
    elif entity.country_code is not None:
        parent_country = _country_code(entity.country_code)
    else:
        parent_country = None
    parent_name: str | None = None

    if entity.country_code is not None and get_entity is not None:
        owners = [
            get_entity(relation.target_id)
            for relation in entity.relations
            if relation.relation_type == "subsidiary_of"
        ]
        parent_name = next((one.canonical_name for one in owners if one), None)

    if parent_country is None and get_entity is not None:
        # Follow the first contained_in / part_of relation to a country parent.
        for relation in entity.relations:
            if relation.relation_type not in PARENT_RELATION_TYPES:
                continue
            parent_entity = get_entity(relation.target_id)
            if parent_entity is None:
                continue
            if parent_entity.iso2 is not None:
                parent_country = _country_code(parent_entity.iso2)
                parent_name = parent_entity.canonical_name
                break
            # Not a country, so look one level further, as from city to region to country.
            for rel2 in parent_entity.relations:
                if rel2.relation_type not in PARENT_RELATION_TYPES:
                    continue
                grandparent = get_entity(rel2.target_id)
                if grandparent is not None and grandparent.iso2 is not None:
                    parent_country = _country_code(grandparent.iso2)
                    parent_name = parent_entity.canonical_name
                    break
            if parent_country is not None:
                break
    return parent_name, parent_country


def namesake_labels(
    entity: EntityRecord, get_entity: Callable[[str], EntityRecord | None]
) -> tuple[str, ...]:
    """Return what can tell *entity* from another one of its name, best first.

    These are its country, its parent and its type. A label that is not known is empty.
    """
    name, country = derive_parent_context(entity, get_entity)
    above = next(
        (
            relation.target_id
            for relation in entity.relations
            if relation.relation_type in PARENT_RELATION_TYPES
        ),
        "",
    )
    # The country of an organization may not be loaded. Its ID still tells it apart.
    parent = get_entity(above) if above else None
    return (
        name or country or "",
        above if parent is None else parent.canonical_name,
        entity.entity_type,
    )


def new_name(
    entity: EntityRecord,
    name: str,
    get_entity: Callable[[str], EntityRecord | None],
) -> str | None:
    """Return the name of *entity* now, or None if *name* is still one of its names.

    *name* comes from a review file and can have one of the labels of
    :func:`namesake_labels` in brackets after it. Accents, punctuation and capitals do
    not count. If only the label is wrong, the new name has the country or parent too.
    """
    held = set(map(_compared, _all_names(entity)))
    if _compared(name) in held:
        return None
    labels = [
        name[bracket.end() : -1]
        for bracket in re.finditer(r" \(", name)
        if name.endswith(")") and _compared(name[: bracket.start()]) in held
    ]
    if not labels:
        return entity.canonical_name
    if any(_is_label(label, entity, get_entity) for label in labels):
        return None
    country, parent, _ = namesake_labels(entity, get_entity)
    label = country or parent
    return f"{entity.canonical_name} ({label})" if label else entity.canonical_name


def _is_label(
    text: str,
    entity: EntityRecord,
    get_entity: Callable[[str], EntityRecord | None],
) -> bool:
    """Whether *text* tells the entity apart, under any name of what is above it."""
    codes = filter(None, (entity.iso2, entity.country_code))
    above = [
        relation.target_id
        for relation in entity.relations
        if relation.relation_type in PARENT_RELATION_TYPES
    ]
    parents = [parent for one in above if (parent := get_entity(one)) is not None]
    labels = {entity.entity_type, *map(_country_code, codes), *above}
    labels.update(name for parent in parents for name in _all_names(parent))
    if _compared(text) in map(_compared, labels):
        return True
    # Without the names of any parent, nothing shows that the label is wrong.
    return bool(above) and not parents


def _all_names(entity: EntityRecord) -> list[str]:
    return [entity.canonical_name, *(name.value for name in entity.names)]


def _compared(name: str) -> str:
    try:
        return _NAMES.normalize(name)
    except NormalizationError:  # Nothing but punctuation.
        return name


def _evidence_tier(
    summary: CandidateSummary, candidate_map: dict[str, Candidate]
) -> MatchTier | None:
    """The tier of the evidence behind *summary*, before ``reported_tier``."""
    candidate = candidate_map.get(summary.entity_id)
    if candidate is None:
        return summary.match_tier
    return derive_candidate_match_tier(candidate)


def _rests_on_correction(
    result: ResolutionResult,
    tier: MatchTier | None,
    candidate_map: dict[str, Candidate],
) -> bool:
    """Whether every match behind the evidence *tier* needed a correction."""
    if result.entity_id is not None:
        winner = candidate_map.get(result.entity_id)
        return winner is not None and is_spelling_correction(winner)
    matched = [s for s in result.candidates if _evidence_tier(s, candidate_map) == tier]
    return bool(matched) and all(s.is_spelling_correction for s in matched)


# Longer names are rare, and each word more costs a lookup.
_MOST_NAME_WORDS = 12


class ResultEnricher:
    """Attaches user-facing metadata to a raw pipeline result."""

    def __init__(
        self,
        store: EntityStore | None,
        sources: list[CandidateSource],
        pack_id: str | None,
        candidate_ordering_key: Callable[[str], int | None] | None,
        *,
        find_parent: Callable[[str], EntityRecord | None] | None = None,
    ) -> None:
        self._store = store
        # An organization can belong to a country, which another store holds.
        self._find_parent = first_found(
            store.get_entity if store is not None else None, find_parent
        )
        self._sources = sources
        self._pack_id = pack_id
        self._candidate_ordering_key = candidate_ordering_key

    def finalize_result(
        self,
        result: ResolutionResult,
        final_candidates: list[Candidate] | None,
        context: ResolutionContext,
        query: Query | None,
        *,
        retain_eligible: Callable[[list[str]], list[str]] | None = None,
    ) -> ResolutionResult:
        """Attach user-facing metadata to a pipeline result.

        Args:
            result: Raw result from the decision policy.
            final_candidates: Full internal candidate list (may be None on early exit).
            context: Resolution context for the call.
            query: Original query (used for spelling hints).
            retain_eligible: Filter for the caller's scope, applied to spelling
                suggestions.
        """
        result = self._attach_recovery_candidates(result, final_candidates)
        candidate_map = {
            candidate.entity_id: candidate for candidate in (final_candidates or [])
        }

        if query is not None and result.status == ResolutionStatus.NO_MATCH:
            result = self._with_near_names(
                result, query.normalized.normalized, retain_eligible=retain_eligible
            )

        entities = self._load_result_entities(result)
        result = self._enrich_result_candidates(result, entities, candidate_map)
        close_candidates = self._close_candidates(result, candidate_map)
        reasons = self._refine_result_reasons(result, close_candidates, context)
        evidence_tier = self._derive_result_match_tier(result, candidate_map)
        corrected = _rests_on_correction(result, evidence_tier, candidate_map)
        return result.model_copy(
            update={
                "pack_id": result.pack_id or self._pack_id,
                "match_tier": reported_tier(evidence_tier, corrected=corrected),
                "is_spelling_correction": corrected,
                "reasons": tuple(reasons),
            }
        )

    def _attach_recovery_candidates(
        self,
        result: ResolutionResult,
        final_candidates: list[Candidate] | None,
    ) -> ResolutionResult:
        """Populate candidate summaries for recovery-oriented outcomes."""
        if result.candidates or not final_candidates:
            return result
        if result.status not in {
            ResolutionStatus.RESOLVED,
            ResolutionStatus.AMBIGUOUS,
            ResolutionStatus.NO_MATCH,
        }:
            return result

        summaries = tuple(
            build_candidate_summary(candidate)
            for candidate in final_candidates[:DEFAULT_TOP_K_RESULTS]
        )
        return result.model_copy(update={"candidates": summaries})

    def _with_near_names(
        self,
        result: ResolutionResult,
        text: str,
        *,
        retain_eligible: Callable[[list[str]], list[str]] | None,
    ) -> ResolutionResult:
        """Add the owners of names that are near a text without a match.

        A search can find names that hold the text and miss a shorter one: "Netherland"
        finds the Netherlands Antilles and is one letter from the Netherlands. The first
        candidate stays, because the reason of the result is about it.
        """
        listed = result.candidates
        found = self._spelling_suggestions(
            text, retain_eligible=retain_eligible, one_letter_only=bool(listed)
        )
        if not listed:
            found = found or self._named_at_start(text, retain_eligible=retain_eligible)
        known = {candidate.entity_id for candidate in listed}
        added = [candidate for candidate in found if candidate.entity_id not in known]
        added = added[: DEFAULT_TOP_K_RESULTS - len(listed)]
        if not added:
            return result
        rejected = result._rejected_ids
        result = result.model_copy(update={"candidates": (*listed, *added)})
        if listed:
            rejected = rejected | {candidate.entity_id for candidate in added}
        result._rejected_ids = rejected
        return result

    def _load_result_entities(
        self,
        result: ResolutionResult,
    ) -> dict[str, EntityRecord]:
        """Load entities referenced by the public result payload.

        Result candidates are capped at DEFAULT_TOP_K_RESULTS (5), so a few
        cached single-entity fetches are cheaper than a 4-statement bulk
        query that re-pays parse, fetchall, and pydantic validation cost
        for the same entities the scoring path likely just touched.
        """
        if not result.candidates:
            return {}
        store = self._require_store()
        ids = [summary.entity_id for summary in result.candidates]
        if len(ids) <= DEFAULT_TOP_K_RESULTS:
            entities: dict[str, EntityRecord] = {}
            for eid in ids:
                ent = store.get_entity(eid)
                if ent is not None:
                    entities[eid] = ent
            return entities
        return store.bulk_get_entities(ids)

    def _enrich_result_candidates(
        self,
        result: ResolutionResult,
        entities: dict[str, EntityRecord],
        candidate_map: dict[str, Candidate],
    ) -> ResolutionResult:
        """Populate display metadata on result candidates using loaded entities."""
        if not result.candidates:
            return result

        # Only AMBIGUOUS results look up parents, so RESOLVED pays no extra reads.
        parent_context: dict[str, tuple[str | None, str | None]] = {}
        if result.status == ResolutionStatus.AMBIGUOUS:
            parent_context = self._resolve_parent_context(
                result.candidates[:LISTED_CANDIDATES], entities
            )

        enriched = []
        for summary in result.candidates:
            entity = entities.get(summary.entity_id)
            candidate = candidate_map.get(summary.entity_id)
            match_tier = summary.match_tier
            corrected = summary.is_spelling_correction
            if match_tier is None and candidate is not None:
                corrected = is_spelling_correction(candidate)
                match_tier = reported_tier(
                    derive_candidate_match_tier(candidate), corrected=corrected
                )
            parent_name, parent_country = parent_context.get(
                summary.entity_id, (None, None)
            )
            enriched.append(
                summary.model_copy(
                    update={
                        "canonical_name": (
                            entity.canonical_name if entity is not None else None
                        ),
                        "entity_type": entity.entity_type
                        if entity is not None
                        else None,
                        "pack_id": summary.pack_id or self._pack_id,
                        "match_tier": match_tier,
                        "is_spelling_correction": corrected,
                        "parent_name": parent_name,
                        "parent_country": parent_country,
                    }
                )
            )

        # Specific types precede aggregating ones when score buckets are
        # equal. Applies only when both classes are present.
        if self._candidate_ordering_key is not None:
            ordering_key = self._candidate_ordering_key

            def rank_of(c: CandidateSummary) -> int:
                r = ordering_key(c.entity_type) if c.entity_type else None
                return 99 if r is None else r

            ranks: dict[str, int] = {c.entity_id: rank_of(c) for c in enriched}
            has_specific = any(r <= 1 for r in ranks.values())
            has_aggregating = any(2 <= r <= 3 for r in ranks.values())
            if has_specific and has_aggregating:
                enriched = sorted(
                    enriched,
                    key=lambda c: (
                        c.entity_id in result._rejected_ids,
                        -round(c.score or 0.0, 3),
                        ranks[c.entity_id],
                    ),
                )

        return result.model_copy(update={"candidates": tuple(enriched)})

    def _resolve_parent_context(
        self,
        summaries: tuple[CandidateSummary, ...],
        entities: dict[str, EntityRecord],
    ) -> dict[str, tuple[str | None, str | None]]:
        """Derive (parent_name, parent_country) for each candidate in *summaries*.

        Absent entities are omitted.
        """
        return {
            summary.entity_id: derive_parent_context(entity, self._find_parent)
            for summary in summaries
            if (entity := entities.get(summary.entity_id)) is not None
        }

    def _derive_result_match_tier(
        self,
        result: ResolutionResult,
        candidate_map: dict[str, Candidate],
    ) -> MatchTier | None:
        """Determine the tier of the evidence behind the result."""
        if result.match_tier is not None:
            return result.match_tier
        if result.entity_id:
            winning_candidate = candidate_map.get(result.entity_id)
            if winning_candidate is not None:
                return derive_candidate_match_tier(winning_candidate)
        if result.candidates:
            ranked_tiers = [
                _evidence_tier(summary, candidate_map) for summary in result.candidates
            ]
            return max(
                ranked_tiers,
                key=match_tier_rank,
                default=None,
            )
        return None

    def _refine_result_reasons(
        self,
        result: ResolutionResult,
        close_candidates: list[Candidate],
        context: ResolutionContext,
    ) -> list[ReasonCode]:
        """Replace generic ambiguity reasons with actionable collision reasons."""
        reasons = list(result.reasons)
        if result.status != ResolutionStatus.AMBIGUOUS or not reasons:
            return reasons
        if reasons[0] != ReasonCode.AMBIGUOUS_LOW_GAP:
            return reasons

        if self._has_parent_conflict(close_candidates, context):
            return [ReasonCode.CONTEXT_PARENT_CONFLICT]
        if self._has_country_conflict(close_candidates, context):
            return [ReasonCode.CONTEXT_COUNTRY_CONFLICT]
        if self._looks_like_sibling_collision(result):
            return [ReasonCode.AMBIGUOUS_SIBLING_ENTITIES]
        return reasons

    def _spelling_suggestions(
        self,
        query_text: str,
        *,
        retain_eligible: Callable[[list[str]], list[str]] | None = None,
        one_letter_only: bool = False,
    ) -> list[CandidateSummary]:
        """Build CandidateSummary entries from spelling suggestions.

        Walks each source's spelling_suggestions(), looks up entity IDs for each
        corrected term, deduplicates by entity_id, and caps at 3 candidates.
        Skips zero-edit suggestions (term == query_text), terms with no entity
        match, and corrections that replace the name of another entity.
        """
        store = self._require_store()
        seen: set[str] = set()
        candidates: list[CandidateSummary] = []
        for source in self._sources:
            try:
                suggestions = source.spelling_suggestions(query_text)
            except Exception:
                logger.warning(
                    "Spelling suggestions of source %r failed",
                    source.name,
                    exc_info=True,
                )
                continue
            for suggestion in suggestions:
                if suggestion.term == query_text:
                    continue
                if one_letter_only and (
                    len(query_text) < ONE_EDIT_LETTERS
                    or OSA.distance(query_text, suggestion.term) > 1
                ):
                    continue
                entity_ids = without_replaced_names(
                    query_text,
                    suggestion.term,
                    store.lookup_name_exact(
                        suggestion.term,
                        name_kinds=source._name_kinds,
                    ),
                    store,
                )
                if retain_eligible is not None:
                    entity_ids = retain_eligible(entity_ids)
                for entity_id in entity_ids:
                    if entity_id in seen:
                        continue
                    seen.add(entity_id)
                    candidates.append(
                        CandidateSummary(
                            entity_id=entity_id,
                            match_tier=MatchTier.FUZZY,
                            is_spelling_correction=True,
                        )
                    )
                    if len(candidates) >= 3:
                        return candidates
            if len(candidates) >= 3:
                return candidates
        return candidates

    def _named_at_start(
        self,
        query_text: str,
        *,
        retain_eligible: Callable[[list[str]], list[str]] | None = None,
    ) -> list[CandidateSummary]:
        """List the owners of the longest name of several words that begins the text.

        "Kibera School, Nairobi" is no match for "Kibera School", but a reviewer may
        accept it.
        """
        store = self._require_store()
        words = query_text.split()
        for count in range(min(len(words) - 1, _MOST_NAME_WORDS), 1, -1):
            entity_ids = store.lookup_name_exact(" ".join(words[:count]).rstrip(",;:-"))
            if retain_eligible is not None:
                entity_ids = retain_eligible(entity_ids)
            if entity_ids:
                return [
                    CandidateSummary(entity_id=entity_id, match_tier=MatchTier.FTS)
                    for entity_id in entity_ids[:3]
                ]
        return []

    def _close_candidates(
        self,
        result: ResolutionResult,
        candidate_map: dict[str, Candidate],
    ) -> list[Candidate]:
        """Return internal candidates corresponding to public candidates in order."""
        if not candidate_map or not result.candidates:
            return []
        return [
            candidate_map[summary.entity_id]
            for summary in result.candidates
            if summary.entity_id in candidate_map
        ]

    def _has_parent_conflict(
        self,
        candidates: list[Candidate],
        context: ResolutionContext,
    ) -> bool:
        """Return True when provided parent context does not isolate a winner."""
        if not context.parent_ids or not candidates:
            return False
        parent_outcomes = [
            outcome.passed
            for candidate in candidates
            for outcome in candidate.constraint_outcomes
            if outcome.role
            in {ConstraintRole.PARENT_SCOPE, ConstraintRole.CONTAINMENT_SCOPE}
        ]
        if not parent_outcomes:
            return False
        true_count = sum(outcome is True for outcome in parent_outcomes)
        return true_count != 1

    def _has_country_conflict(
        self,
        candidates: list[Candidate],
        context: ResolutionContext,
    ) -> bool:
        """Return True when provided country context still leaves a collision."""
        if not context.country or not candidates:
            return False
        country_outcomes = [
            outcome.passed
            for candidate in candidates
            for outcome in candidate.constraint_outcomes
            if outcome.role == ConstraintRole.COUNTRY_SCOPE
        ]
        if not country_outcomes:
            return False
        true_count = sum(outcome is True for outcome in country_outcomes)
        return true_count != 1

    def _looks_like_sibling_collision(self, result: ResolutionResult) -> bool:
        """Return True when ambiguous candidates appear to be sibling entities."""
        if len(result.candidates) < 2:
            return False
        entity_types = {
            summary.entity_type for summary in result.candidates if summary.entity_type
        }
        if len(entity_types) == 1:
            return True
        return all(
            summary.pack_id == result.candidates[0].pack_id
            for summary in result.candidates
            if summary.pack_id is not None
        )

    def _require_store(self) -> EntityStore:
        """Return the configured store or raise if missing."""
        if self._store is None:
            raise ValueError("Pipeline requires a store to be configured")
        return self._store
