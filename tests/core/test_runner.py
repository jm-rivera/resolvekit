"""Tests for the pipeline runner."""

import pytest

from resolvekit._core.model import MatchTier
from tests.conftest import single_pack_runner


class TestPipelineRunner:
    """Tests for PipelineRunner."""

    def test_runner_creation(self):
        from resolvekit._core.engine.decision import ThresholdDecisionPolicy
        from resolvekit._core.engine.runner import PipelineRunner
        from resolvekit._core.explain import NullTraceSink

        runner = PipelineRunner(
            trace_sink=NullTraceSink(),
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )
        assert runner is not None

    def test_runner_requires_store(self):
        from resolvekit._core.engine.decision import ThresholdDecisionPolicy
        from resolvekit._core.engine.runner import PipelineRunner
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import NormalizedText, Query, ResolutionContext

        runner = PipelineRunner(
            trace_sink=NullTraceSink(),
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )

        query = Query(
            raw_text="USA",
            normalized=NormalizedText(original="USA", normalized="usa"),
        )
        context = ResolutionContext()

        with pytest.raises(ValueError, match="store"):
            runner.resolve_detailed(query, context)

    def test_runner_with_mock_source_and_store(self):
        from resolvekit._core.engine.interfaces import (
            CandidateSource,
            DecisionPolicy,
        )
        from resolvekit._core.explain import MemoryTraceSink
        from resolvekit._core.model import (
            CandidateEvidence,
            CandidateSummary,
            EntityRecord,
            GenerationContext,
            MatchTier,
            NormalizedText,
            Query,
            ReasonCode,
            ResolutionContext,
            ResolutionResult,
            ResolutionStatus,
        )
        from resolvekit._core.store import EntityStore

        class MockStore(EntityStore):
            def get_entity(self, entity_id: str) -> EntityRecord | None:
                if entity_id == "country/USA":
                    return EntityRecord(
                        entity_id="country/USA",
                        entity_type="geo.country",
                        canonical_name="United States",
                        canonical_name_norm="united states",
                    )
                return None

            def lookup_code(self, system: str, value_norm: str) -> list[str]:
                if system == "iso2" and value_norm == "us":
                    return ["country/USA"]
                return []

            def lookup_name_exact(self, value_norm: str, name_kinds=None) -> list[str]:
                return []

            def search_fulltext(self, query_norm: str, fields=None, limit: int = 10):
                return []

            def bulk_get_entities(
                self, entity_ids: list[str]
            ) -> dict[str, EntityRecord]:
                return {eid: e for eid in entity_ids if (e := self.get_entity(eid))}

        class MockCodeSource(CandidateSource):
            tier = MatchTier.EXACT_CODE

            @property
            def name(self) -> str:
                return "mock_exact_code"

            def generate(self, ctx: GenerationContext):
                if ctx.text_norm.upper() in ("US", "USA"):
                    return [
                        CandidateEvidence(
                            entity_id="country/USA",
                            source_name=self.name,
                            raw_score=1.0,
                            rank=1,
                            matched_field="code.iso2",
                            matched_value="US",
                            match_tier=self.tier,
                        )
                    ]
                return []

        class MockDecisionPolicy(DecisionPolicy):
            def decide(self, query, context, candidates, trace) -> ResolutionResult:
                if candidates:
                    top = candidates[0]
                    return ResolutionResult(
                        status=ResolutionStatus.RESOLVED,
                        entity_id=top.entity_id,
                        score=top.scores.calibrated_score,
                        candidates=[
                            CandidateSummary(
                                entity_id=top.entity_id,
                                score=top.scores.calibrated_score,
                            )
                        ],
                        reasons=[ReasonCode.EXACT_CODE_MATCH],
                    )
                return ResolutionResult(
                    status=ResolutionStatus.NO_MATCH,
                    reasons=[ReasonCode.NO_CANDIDATES],
                )

        trace_sink = MemoryTraceSink()
        runner = single_pack_runner(
            trace_sink=trace_sink,
            store=MockStore(),
            sources=[MockCodeSource()],
            decision_policy=MockDecisionPolicy(),
        )

        query = Query(
            raw_text="US",
            normalized=NormalizedText(original="US", normalized="us"),
        )
        context = ResolutionContext()

        result = runner.resolve(query, context)

        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "country/USA"
        assert ReasonCode.EXACT_CODE_MATCH in result.reasons
        assert result.candidates[0].canonical_name == "United States"
        assert result.candidates[0].entity_type == "geo.country"

        events = trace_sink.get_events()
        assert len(events) > 0

    def test_deadline_already_expired_skips_sources(self):
        """An already-expired deadline is detected before any source runs."""
        import time

        from resolvekit._core.engine.interfaces import CandidateSource
        from resolvekit._core.engine.runner import PipelineRunner
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ReasonCode,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit._core.store import EntityStore

        sources_called = []

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        class TrackingSource(CandidateSource):
            tier = MatchTier.FTS

            @property
            def name(self):
                return "tracking_source"

            def generate(self, ctx: GenerationContext):
                sources_called.append(True)
                return []

        from resolvekit._core.engine.decision import ThresholdDecisionPolicy

        runner = PipelineRunner(
            trace_sink=NullTraceSink(),
            store=MockStore(),
            sources=[TrackingSource()],
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )

        query = Query(
            raw_text="test",
            normalized=NormalizedText(original="test", normalized="test"),
        )

        past_deadline = time.monotonic() - 1.0

        start = time.monotonic()
        result = runner.resolve_detailed(
            query=query,
            context=ResolutionContext(),
            deadline=past_deadline,
        ).result
        elapsed = time.monotonic() - start

        assert result.status == ResolutionStatus.ERROR
        assert ReasonCode.TIMEOUT in result.reasons
        assert elapsed < 0.1, (
            f"Expired deadline should return immediately, took {elapsed:.3f}s"
        )
        assert not sources_called, (
            "No sources should run when deadline is already expired"
        )

    def test_deadline_expires_between_sources(self):
        """A deadline that expires during the first source blocks the second source."""
        import time

        from resolvekit._core.engine.interfaces import CandidateSource
        from resolvekit._core.engine.runner import PipelineRunner
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ReasonCode,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit._core.store import EntityStore

        sources_called = []

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        class SlowSource(CandidateSource):
            tier = MatchTier.FTS

            @property
            def name(self):
                return "slow_source"

            def generate(self, ctx: GenerationContext):
                sources_called.append("slow")
                time.sleep(0.15)
                return []

        class FastSource(CandidateSource):
            tier = MatchTier.FTS

            @property
            def name(self):
                return "fast_source"

            def generate(self, ctx: GenerationContext):
                sources_called.append("fast")
                return []

        from resolvekit._core.engine.decision import ThresholdDecisionPolicy

        runner = PipelineRunner(
            trace_sink=NullTraceSink(),
            store=MockStore(),
            sources=[SlowSource(), FastSource()],
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )

        query = Query(
            raw_text="test",
            normalized=NormalizedText(original="test", normalized="test"),
        )

        start = time.monotonic()
        result = runner.resolve_detailed(
            query=query,
            context=ResolutionContext(),
            deadline=time.monotonic() + 0.05,
        ).result
        elapsed = time.monotonic() - start

        assert result.status == ResolutionStatus.ERROR
        assert ReasonCode.TIMEOUT in result.reasons
        # SlowSource ran (deadline hadn't expired when it was checked before SlowSource)
        # FastSource was skipped (deadline expired after SlowSource completed)
        assert "slow" in sources_called
        assert "fast" not in sources_called, (
            "FastSource should be skipped after deadline expired"
        )
        assert elapsed < 0.3, f"Took {elapsed:.3f}s"


class TestSuggestNamesCacheBound:
    """_suggest_names_cache must stay bounded regardless of distinct filter keys."""

    def _make_runner(self, store):
        from resolvekit._core.engine.decision import ThresholdDecisionPolicy
        from resolvekit._core.explain import NullTraceSink

        return single_pack_runner(
            trace_sink=NullTraceSink(),
            store=store,
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )

    def test_cache_stays_bounded_after_many_distinct_keys(self):
        from resolvekit._core.engine.runner import _SUGGEST_NAMES_CACHE_MAX
        from resolvekit._core.model import EntityRecord
        from resolvekit._core.store import EntityStore

        calls: list[frozenset[str] | None] = []

        class TrackingStore(EntityStore):
            def get_entity(self, entity_id: str) -> EntityRecord | None:
                return None

            def lookup_code(self, system: str, value_norm: str) -> list[str]:
                return []

            def lookup_name_exact(self, value_norm: str, name_kinds=None) -> list[str]:
                return []

            def search_fulltext(self, query_norm: str, fields=None, limit: int = 10):
                return []

            def bulk_get_entities(self, entity_ids: list[str]):
                return {}

            def search_prefix(self, query_norm, field, limit=10):
                return []

            def search_token_infix(
                self, query_norm, *, entity_type_prefixes=None, limit=10
            ):
                return []

            def iter_suggest_names(
                self, *, entity_type_prefixes=None, entity_type_exclude_prefixes=None
            ):
                calls.append(entity_type_prefixes)
                yield ("usa", "country/US", "name", True, "USA")
                yield ("france", "country/FR", "name", True, "France")

        store = TrackingStore()
        runner = self._make_runner(store)

        # Issue 12 distinct filter keys (> _SUGGEST_NAMES_CACHE_MAX = 8).
        for i in range(12):
            key = frozenset({f"type_{i}"})
            runner.suggest_prefix(
                query_norm="usa", top_k=5, fuzzy="always", entity_type_prefixes=key
            )

        assert (
            runner._runners["test"]._suggest_names_cache.cache_info().currsize
            <= _SUGGEST_NAMES_CACHE_MAX
        )

    def test_cache_hit_returns_correct_results(self):
        """A key retrieved on second call returns the same list without re-fetching."""
        from resolvekit._core.model import EntityRecord
        from resolvekit._core.store import EntityStore

        call_count = 0

        class CountingStore(EntityStore):
            def get_entity(self, entity_id: str) -> EntityRecord | None:
                return None

            def lookup_code(self, system: str, value_norm: str) -> list[str]:
                return []

            def lookup_name_exact(self, value_norm: str, name_kinds=None) -> list[str]:
                return []

            def search_fulltext(self, query_norm: str, fields=None, limit: int = 10):
                return []

            def bulk_get_entities(self, entity_ids: list[str]):
                return {}

            def search_prefix(self, query_norm, field, limit=10):
                return []

            def search_token_infix(
                self, query_norm, *, entity_type_prefixes=None, limit=10
            ):
                return []

            def iter_suggest_names(
                self, *, entity_type_prefixes=None, entity_type_exclude_prefixes=None
            ):
                nonlocal call_count
                call_count += 1
                yield ("test", "entity/TEST", "name", True, "Test")

        store = CountingStore()
        runner = self._make_runner(store)
        key = frozenset({"geo.country"})

        runner.suggest_prefix(
            query_norm="te", top_k=5, fuzzy="always", entity_type_prefixes=key
        )
        runner.suggest_prefix(
            query_norm="te", top_k=5, fuzzy="always", entity_type_prefixes=key
        )

        assert call_count == 1, (
            "iter_suggest_names called more than once for the same key"
        )
