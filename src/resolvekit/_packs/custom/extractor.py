"""Feature extractor for the custom domain pack."""

from resolvekit._core.engine import FeatureExtractor
from resolvekit._core.explain import TraceSink
from resolvekit._core.explain.events import EventType, TraceEvent
from resolvekit._core.explain.helpers import trace_enabled
from resolvekit._core.model import Candidate, MatchTier, Query, ResolutionContext
from resolvekit._core.store import EntityStore
from resolvekit._packs.custom.features import CustomFeaturesV1

# GenericPack.record_rules writes the same version into the packs built from records.
_SCHEMA_VERSION = "custom.features.v1"


class CustomFeatureExtractor(FeatureExtractor):
    """Extract typed features for custom-domain candidates.

    Populates CustomFeaturesV1 from candidate evidence and retrieval signals.
    """

    @property
    def schema_version(self) -> str:
        return _SCHEMA_VERSION

    def extract(
        self,
        query: Query,
        context: ResolutionContext,
        candidate: Candidate,
        store: EntityStore,
        trace: TraceSink,
    ) -> CustomFeaturesV1:
        exact_code_hit = False
        exact_name_hit = False
        fts_bm25_norm = None

        for ev in candidate.sources:
            if ev.match_tier == MatchTier.EXACT_CODE:
                exact_code_hit = True
            elif ev.match_tier == MatchTier.EXACT_NAME:
                exact_name_hit = True
            elif ev.source_name == "custom_fts":
                fts_bm25_norm = ev.raw_score

        # Fuzzy signals are populated by CustomFuzzySource into retrieval.signals.
        fuzzy_edit_sim = candidate.retrieval.signals.get("fuzzy_edit_sim")
        fuzzy_token_sim = candidate.retrieval.signals.get("fuzzy_token_sim")

        features = CustomFeaturesV1(
            exact_code_hit=exact_code_hit,
            exact_name_hit=exact_name_hit,
            fts_bm25_norm=fts_bm25_norm,
            fuzzy_edit_sim=fuzzy_edit_sim,
            fuzzy_token_sim=fuzzy_token_sim,
            query_len=len(query.normalized.normalized),
        )

        if trace_enabled(trace):
            trace.emit(
                TraceEvent(
                    event_type=EventType.FEATURES_EXTRACTED,
                    source="custom_feature_extractor",
                    data={
                        "schema_version": self.schema_version,
                        "entity_id": candidate.entity_id,
                        "exact_code_hit": exact_code_hit,
                        "exact_name_hit": exact_name_hit,
                    },
                )
            )

        return features
