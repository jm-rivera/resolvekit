"""Feature extractor for geo domain pack."""

import math
from typing import override

from rapidfuzz import fuzz

from resolvekit._core.engine import FeatureExtractor
from resolvekit._core.engine.tier_utils import (
    SPELLING_EDITS_SIGNAL,
    only_lacks_letters,
    spelling_correction,
)
from resolvekit._core.explain import TraceSink
from resolvekit._core.explain.events import EventType, TraceEvent
from resolvekit._core.explain.helpers import trace_enabled
from resolvekit._core.model import (
    Candidate,
    ConstraintRole,
    EntityRecord,
    MatchTier,
    Query,
    ResolutionContext,
)
from resolvekit._core.model.query import _SpanContext
from resolvekit._core.store import EntityStore
from resolvekit._packs.geo.features import GeoFeaturesV1
from resolvekit._packs.geo.scoring import (
    ACRONYM_REGION_RANK,
    WELL_KNOWN_PLACE_PROMINENCE,
    is_acronym_shaped,
)
from resolvekit._packs.geo.sources.folded_name import FOLDED_NAME_SOURCE
from resolvekit._shared.sources.symspell_base import SYMSPELL_SHORT_QUERY_MAX_LENGTH

GEO_HIERARCHY_RANK: dict[str, float] = {
    "geo.continent": 1.0,
    "geo.continental_union": 0.9,
    "geo.country": 0.85,
    # Intergovernmental bodies (NATO, OECD, UN). Above sub-continental regions, so a
    # group beats a same-named region on a tie, and below countries.
    "geo.organization": 0.80,
    "geo.subregion": 0.78,
    "geo.region": 0.75,
    "geo.city": 0.70,
    "geo.admin1": 0.65,
    "geo.admin2": 0.55,
    "geo.admin3": 0.40,
    "geo.admin4": 0.35,
    "geo.admin5": 0.25,
}


def _hierarchy_rank_of(entity: EntityRecord) -> float | None:
    """Return the rank of a type. The records of a published group rank by their part.

    The record of the group ranks as a body. Another record that stands for it, such
    as its area in published statistics, ranks as a region.
    """
    if entity.entity_type not in ("geo.organization", "geo.region"):
        return GEO_HIERARCHY_RANK.get(entity.entity_type)
    # Imported here, because most queries need no group.
    from resolvekit._core.groups import is_published_group, shipped_groups

    if not shipped_groups().for_entity(entity.entity_id):
        return GEO_HIERARCHY_RANK[entity.entity_type]
    kind = "geo.organization" if is_published_group(entity.entity_id) else "geo.region"
    return GEO_HIERARCHY_RANK[kind]


def names_place(
    query: Query,
    context: ResolutionContext,
    candidates: list[Candidate],
    store: EntityStore,
) -> bool:
    """Whether text shaped like an acronym is the name of a place below region rank.

    The name must be stored as typed, apart from its case, and its owner must be
    among the candidates, which hold only what the caller's context allows.
    A name that a country, region or group shares does not count. Neither does
    one of admin3 to admin5, because many acronyms are the name of a village,
    unless the place is as well known as a city of a million people ("KARACHI").
    When the caller asks only for places, those count, and so does a name found
    without its accents. A mention found by ``parse()`` is read as an acronym.
    """
    if isinstance(context, _SpanContext):
        return False
    wanted = context.entity_types
    only_places = query.domains == frozenset({"geo"}) or (
        bool(wanted) and all(t.startswith("geo.") for t in wanted)
    )
    typed = query.normalized.normalized
    owners = {
        candidate.entity_id
        for candidate in candidates
        for ev in candidate.sources
        if (ev.match_tier is MatchTier.EXACT_NAME and ev.matched_value == typed)
        or (only_places and ev.source_name == FOLDED_NAME_SOURCE)
    }
    if not owners:
        return False
    types = store.entity_types_by_id(owners).values()
    ranks = [GEO_HIERARCHY_RANK.get(t, 0.0) for t in types]
    if max(ranks) >= ACRONYM_REGION_RANK:
        return False
    if only_places or max(ranks) >= GEO_HIERARCHY_RANK["geo.admin2"]:
        return True
    return any(
        (owner.prominence or 0.0) >= WELL_KNOWN_PLACE_PROMINENCE
        for owner in store.bulk_get_entities(list(owners)).values()
    )


class GeoFeatureExtractor(FeatureExtractor):
    """Extracts typed GeoFeaturesV1 from candidates.

    Reads evidence from candidate.sources and constraint outcomes
    to populate the feature schema.
    """

    @property
    def schema_version(self) -> str:
        return "geo.features.v1"

    @override
    def _read_query(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        store: EntityStore,
    ) -> None:
        if is_acronym_shaped(query.normalized.original) and names_place(
            query, context, candidates, store
        ):
            for candidate in candidates:
                candidate._set_place_in_capitals()

    def extract(
        self,
        query: Query,
        context: ResolutionContext,
        candidate: Candidate,
        store: EntityStore,
        trace: TraceSink,
    ) -> GeoFeaturesV1:
        # Query features
        query_text = query.normalized.original
        query_len = len(query_text)
        query_has_digits = any(c.isdigit() for c in query_text)
        # ``query_is_upper`` turns on the scorer's suppression of acronym matches on
        # small places (NASA, admin "Nasa"). Dotted abbreviations (U.S.A., D.C.) alias
        # geo entities and are not bare acronyms. The name of a place (DENVER) scores as
        # it does in title case.
        query_is_upper = (
            query_text.isupper()
            and "." not in query_text
            and not candidate._place_in_capitals
        )

        # Retrieval features from sources
        exact_code_hit = False
        exact_name_hit = False
        fts_bm25_norm = None
        fts_bm25_raw = None
        symspell_edit_norm = None
        corrected_name_hit = False
        optional_phrase_hit = False

        for ev in candidate.sources:
            if ev.match_tier == MatchTier.EXACT_CODE:
                exact_code_hit = True
            elif ev.match_tier == MatchTier.EXACT_NAME:
                # A name that only lacks its accents has no wrong letter.
                if (
                    SPELLING_EDITS_SIGNAL in ev.signals
                    and ev.source_name != FOLDED_NAME_SOURCE
                ):
                    corrected_name_hit = True
                else:
                    exact_name_hit = True
            elif ev.source_name == "geo_fts":
                fts_bm25_norm = ev.raw_score
                raw_bm25 = ev.signals.get("bm25_raw")
                if raw_bm25 is not None:
                    fts_bm25_raw = min(
                        math.log1p(abs(raw_bm25)) / math.log1p(50.0),
                        1.0,
                    )
            elif ev.source_name == "geo_symspell":
                symspell_edit_norm = ev.raw_score
            elif ev.source_name.endswith("optional_phrase"):
                optional_phrase_hit = True

        # Fuzzy signals are on ``retrieval`` and have no evidence record of their own.
        fuzzy_edit_sim = candidate.retrieval.signals.get("fuzzy_edit_sim")
        fuzzy_token_sim = candidate.retrieval.signals.get("fuzzy_token_sim")

        correction = spelling_correction(candidate)
        correction_sim = None
        completes_short_text = False
        if correction is not None:
            typed = query.normalized.normalized
            # The corrected text is not a name of the entity when full-text search
            # found it. The similarity to its names is then the lower one.
            correction_sim = min(
                max(fuzz.ratio(typed, text) for text in correction.texts) / 100.0,
                1.0 if fuzzy_edit_sim is None else fuzzy_edit_sim,
            )
            completes_short_text = len(
                typed
            ) <= SYMSPELL_SHORT_QUERY_MAX_LENGTH and any(
                only_lacks_letters(typed, text) for text in correction.texts
            )

        retrieval_rank_inv = None
        if candidate.retrieval.best_rank:
            retrieval_rank_inv = 1.0 / candidate.retrieval.best_rank

        # Constraint features
        containment_pass = None
        type_pass = None
        temporal_pass = None

        for co in candidate.constraint_outcomes:
            if co.role == ConstraintRole.CONTAINMENT_SCOPE:
                containment_pass = co.passed
            elif co.role == ConstraintRole.TYPE_SCOPE:
                type_pass = co.passed
            elif co.role == ConstraintRole.TEMPORAL_SCOPE:
                temporal_pass = co.passed

        hierarchy_rank = None
        entity = store.get_entity(candidate.entity_id)
        if entity is not None:
            hierarchy_rank = _hierarchy_rank_of(entity)

        candidate_prominence = entity.prominence if entity is not None else None

        # FTS name overlap: max Jaccard between query tokens and any name token set.
        fts_name_overlap = None
        if fts_bm25_norm is not None and entity is not None:
            query_tokens = set(query.normalized.normalized.split())
            best_jaccard = 0.0
            for norm in (
                entity.canonical_name_norm,
                *(nr.value_norm for nr in entity.names),
            ):
                name_tokens = set(norm.split())
                union_size = len(query_tokens | name_tokens)
                if union_size > 0:
                    best_jaccard = max(
                        best_jaccard,
                        len(query_tokens & name_tokens) / union_size,
                    )
            fts_name_overlap = best_jaccard

        features = GeoFeaturesV1(
            # Retrieval
            exact_code_hit=exact_code_hit,
            exact_name_hit=exact_name_hit,
            fts_bm25_norm=fts_bm25_norm,
            fts_bm25_raw=fts_bm25_raw,
            symspell_edit_norm=symspell_edit_norm,
            fuzzy_edit_sim=fuzzy_edit_sim,
            fuzzy_token_sim=fuzzy_token_sim,
            retrieval_rank_inv=retrieval_rank_inv,
            fts_name_overlap=fts_name_overlap,
            correction_edits=correction.edits if correction else None,
            correction_sim=correction_sim,
            completes_short_text=completes_short_text,
            corrected_name_hit=corrected_name_hit,
            # Query
            query_len=query_len,
            query_has_digits=query_has_digits,
            query_is_upper=query_is_upper,
            # Constraints
            containment_pass=containment_pass,
            type_pass=type_pass,
            temporal_pass=temporal_pass,
            # Candidate
            hierarchy_rank=hierarchy_rank,
            candidate_prominence=candidate_prominence,
            optional_phrase_hit=optional_phrase_hit,
        )

        if trace_enabled(trace):
            trace.emit(
                TraceEvent(
                    event_type=EventType.FEATURES_EXTRACTED,
                    source="geo_feature_extractor",
                    data={"schema_version": self.schema_version},
                )
            )

        return features
