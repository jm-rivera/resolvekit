"""Tests for pipeline stage module functions in core.engine._stages.

Each test calls a stage function directly with constructed inputs.
"""

import time
from collections import defaultdict

import pytest

from resolvekit._core.engine import _stages
from resolvekit._core.engine.decision import ThresholdDecisionPolicy
from resolvekit._core.engine.interfaces import CandidateSource, Constraint, SourcePhase
from resolvekit._core.engine.tier_utils import (
    DEFAULT_FALLBACK_SCORE,
    SPELLING_EDITS_SIGNAL,
)
from resolvekit._core.explain import NullTraceSink
from resolvekit._core.model import (
    Candidate,
    CandidateEvidence,
    GenerationContext,
    MatchTier,
    NormalizedText,
    Query,
    ResolutionContext,
    RetrievalSummary,
    ScoreSummary,
)
from resolvekit._core.store import EntityStore
from resolvekit._packs.custom.sources import CustomFuzzyRetrievalSource
from resolvekit._packs.geo.sources import (
    GeoExactCodeSource,
    GeoExactNameSource,
    GeoFuzzyRetrievalSource,
)
from tests.conftest import MockEntityStore, make_query


class _MockStore(EntityStore):
    """Stub store. The stage functions read no entity data and GenerationContext
    needs only the reference."""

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


def _make_runner(*, sources=None, store=None):
    """Build a PipelineRunner for the config and budget attributes that the stage
    functions take as arguments."""
    from resolvekit._core.engine.runner import PipelineRunner

    return PipelineRunner(
        trace_sink=NullTraceSink(),
        store=store,
        sources=sources or [],
        decision_policy=ThresholdDecisionPolicy(
            score_threshold=0.8,
            min_gap=0.1,
            gap_inclusive=True,
        ),
    )


def _ev(
    entity_id,
    *,
    source_name="src",
    raw_score=None,
    rank=None,
    signals=None,
    match_tier=MatchTier.FTS,
) -> CandidateEvidence:
    return CandidateEvidence(
        entity_id=entity_id,
        source_name=source_name,
        raw_score=raw_score,
        rank=rank,
        signals=signals or {},
        match_tier=match_tier,
    )


def _candidate(
    entity_id,
    *,
    sources,
    best_raw_score=None,
    best_source="src",
    best_rank=None,
    signals=None,
) -> Candidate:
    placeholder = (
        best_raw_score if best_raw_score is not None else DEFAULT_FALLBACK_SCORE
    )
    return Candidate(
        entity_id=entity_id,
        sources=sources,
        retrieval=RetrievalSummary(
            best_source=best_source,
            best_rank=best_rank,
            best_raw_score=best_raw_score,
            signals=signals or {},
        ),
        scores=ScoreSummary(
            raw_score=placeholder,
            calibrated_score=min(max(placeholder, 0.0), 1.0),
        ),
    )


_QUERY = Query(
    raw_text="test",
    normalized=NormalizedText(original="test", normalized="test"),
)
_CONTEXT = ResolutionContext()


class _StaticSource(CandidateSource):
    """Returns a fixed evidence list, with a configurable phase and tier."""

    def __init__(
        self, name, evidence, *, phase=SourcePhase.RETRIEVE, tier=MatchTier.FTS
    ):
        self._name = name
        self._evidence = evidence
        self.phase = phase
        self._tier = tier

    @property
    def name(self):
        return self._name

    @property
    def tier(self):
        return self._tier

    def generate(self, ctx: GenerationContext):
        return list(self._evidence)


class _RecordingSource(CandidateSource):
    """Appends to a caller-supplied list on generate() to detect whether it ran."""

    def __init__(
        self,
        name,
        calls,
        *,
        phase=SourcePhase.RETRIEVE,
        tier=MatchTier.FTS,
        evidence=None,
    ):
        self._name = name
        self._calls = calls
        self.phase = phase
        self._tier = tier
        self._evidence = evidence or []

    @property
    def name(self):
        return self._name

    @property
    def tier(self):
        return self._tier

    def generate(self, ctx: GenerationContext):
        self._calls.append(self._name)
        return list(self._evidence)


@pytest.mark.parametrize("name", ["requires_existing_candidates", "reason_code"])
def test_a_source_with_a_removed_attribute_is_refused(name):
    mixin = type("Mixin", (), {name: True})
    with pytest.raises(TypeError):
        type("Old", (mixin, _StaticSource), {})


@pytest.fixture(params=[GeoFuzzyRetrievalSource, CustomFuzzyRetrievalSource])
def recording_fuzzy(request, monkeypatch):
    """Build a bundled fuzzy source that records its runs as "fuzzy_src"."""

    def build(calls):
        source = request.param()
        monkeypatch.setattr(
            source, "generate", lambda ctx: calls.append("fuzzy_src") or []
        )
        return source

    return build


class TestRunPrimarySources:
    """run_primary_sources accumulation, guards, and deadline."""

    def test_evidence_accumulated_grouped_by_entity_id(self):
        store = _MockStore()
        evidence = [
            _ev("geo/USA", source_name="src_a", raw_score=0.9),
            _ev("geo/CAN", source_name="src_a", raw_score=0.8),
        ]
        sources = [_StaticSource("src_a", evidence)]
        all_evidence = defaultdict(list)
        _stages.run_primary_sources(
            _QUERY,
            _CONTEXT,
            all_evidence,
            NullTraceSink(),
            sources=sources,
            store=store,
            budget=50,
        )

        assert set(all_evidence.keys()) == {"geo/USA", "geo/CAN"}
        assert len(all_evidence["geo/USA"]) == 1
        assert len(all_evidence["geo/CAN"]) == 1
        assert all_evidence["geo/USA"][0].raw_score == pytest.approx(0.9)

    def test_reranker_sources_skipped_in_primary_phase(self):
        store = _MockStore()
        calls = []
        sources = [
            _RecordingSource("primary_src", calls, phase=SourcePhase.RETRIEVE),
            _RecordingSource("reranker_src", calls, phase=SourcePhase.RERANK),
        ]
        all_evidence = defaultdict(list)
        _stages.run_primary_sources(
            _QUERY,
            _CONTEXT,
            all_evidence,
            NullTraceSink(),
            sources=sources,
            store=store,
            budget=50,
        )

        assert "primary_src" in calls
        assert "reranker_src" not in calls

    def test_fuzzy_source_skipped_when_exactly_one_exact_name_entity(
        self, recording_fuzzy
    ):
        store = _MockStore()
        pre_evidence = [_ev("geo/USA", match_tier=MatchTier.EXACT_NAME)]
        calls = []
        sources = [recording_fuzzy(calls)]
        all_evidence = defaultdict(list)
        all_evidence["geo/USA"].extend(pre_evidence)

        _stages.run_primary_sources(
            _QUERY,
            _CONTEXT,
            all_evidence,
            NullTraceSink(),
            sources=sources,
            store=store,
            budget=50,
        )

        assert "fuzzy_src" not in calls, (
            "fuzzy source must be skipped with exactly one EXACT_NAME entity"
        )

    def test_fuzzy_source_runs_when_zero_exact_name_entities(self, recording_fuzzy):
        store = _MockStore()
        calls = []
        sources = [recording_fuzzy(calls)]
        all_evidence = defaultdict(list)
        _stages.run_primary_sources(
            _QUERY,
            _CONTEXT,
            all_evidence,
            NullTraceSink(),
            sources=sources,
            store=store,
            budget=50,
        )

        assert "fuzzy_src" in calls

    def test_fuzzy_source_runs_when_two_entities_have_a_close_correction(
        self, recording_fuzzy
    ):
        store = _MockStore()
        calls = []
        sources = [recording_fuzzy(calls)]
        all_evidence = defaultdict(list)
        for entity_id in ("geo/USA", "geo/CAN"):
            all_evidence[entity_id].append(
                _ev(
                    entity_id,
                    match_tier=MatchTier.EXACT_NAME,
                    signals={SPELLING_EDITS_SIGNAL: 1.0},
                )
            )

        _stages.run_primary_sources(
            _QUERY,
            _CONTEXT,
            all_evidence,
            NullTraceSink(),
            sources=sources,
            store=store,
            budget=50,
        )

        assert "fuzzy_src" in calls

    @pytest.mark.parametrize(
        ("source", "store", "text", "later_runs"),
        [
            (
                GeoExactCodeSource(),
                MockEntityStore(codes={("iso2", "us"): ["country/USA"]}),
                "US",
                False,
            ),
            # Later sources cannot settle a code that two entities share.
            (
                GeoExactCodeSource(),
                MockEntityStore(codes={("iso2", "us"): ["country/USA", "country/X"]}),
                "US",
                False,
            ),
            (
                GeoExactNameSource(),
                MockEntityStore(names={"saint martin": ["country/MAF"]}),
                "Saint Martin",
                False,
            ),
            # Later sources help to separate the owners of a shared name.
            (
                GeoExactNameSource(),
                MockEntityStore(names={"saint martin": ["country/MAF", "country/SXM"]}),
                "Saint Martin",
                True,
            ),
            (GeoExactNameSource(), MockEntityStore(), "Saint Martin", True),
        ],
    )
    def test_exact_geo_match_stops_later_sources(self, source, store, text, later_runs):
        """A decisive exact match leaves out the sources after it."""
        calls = []
        _stages.run_primary_sources(
            make_query(text),
            _CONTEXT,
            defaultdict(list),
            NullTraceSink(),
            sources=[source, _RecordingSource("later", calls)],
            store=store,
            budget=50,
        )

        assert calls == (["later"] if later_runs else [])

    def test_expired_deadline_runs_no_sources(self):
        store = _MockStore()
        calls = []
        sources = [_RecordingSource("src", calls)]
        all_evidence = defaultdict(list)
        past_deadline = time.monotonic() - 1.0

        _stages.run_primary_sources(
            _QUERY,
            _CONTEXT,
            all_evidence,
            NullTraceSink(),
            sources=sources,
            store=store,
            budget=50,
            deadline=past_deadline,
        )

        assert not calls, "no source should run with an already-expired deadline"
        assert len(all_evidence) == 0

    @pytest.mark.parametrize(
        ("evidence_tier", "expected"),
        [
            (MatchTier.FUZZY, MatchTier.FTS),
            # A source may promote evidence above the tier it declares.
            (MatchTier.EXACT_NAME, MatchTier.EXACT_NAME),
        ],
    )
    def test_truncation_reports_strongest_tier(self, evidence_tier, expected):
        class TruncatedSource(_StaticSource):
            def generate(self, ctx):
                ctx.mark_incomplete()
                return super().generate(ctx)

        source = TruncatedSource("src", [_ev("geo/USA", match_tier=evidence_tier)])
        truncated, _ = _stages.run_primary_sources(
            _QUERY,
            _CONTEXT,
            defaultdict(list),
            NullTraceSink(),
            sources=[source],
            store=_MockStore(),
            budget=50,
        )
        assert truncated == expected

    def test_only_exact_sources_run_for_a_code_out_of_scope(self):
        class CodeSource(_StaticSource):
            def generate(self, ctx):
                ctx._mark_code_out_of_scope()
                return []

        calls = []
        _, code_out_of_scope = _stages.run_primary_sources(
            _QUERY,
            _CONTEXT,
            defaultdict(list),
            NullTraceSink(),
            sources=[
                CodeSource("code", [], tier=MatchTier.EXACT_CODE),
                _RecordingSource("exact_name", calls, tier=MatchTier.EXACT_NAME),
                _RecordingSource("fts", calls),
                _RecordingSource("fuzzy", calls, tier=MatchTier.FUZZY),
            ],
            store=_MockStore(),
            budget=50,
        )
        assert code_out_of_scope
        assert calls == ["exact_name"]


@pytest.mark.parametrize(("seconds_left", "expected"), [(60, ["geo/USA"]), (-1, [])])
def test_retrieval_scope_retains_nothing_after_the_deadline(seconds_left, expected):
    class KeepUSA(Constraint):
        name = "keep_usa"

        def retrieval_scope(self, context):
            return True

        def apply(self, *, query, context, candidates, store, trace):
            return [c for c in candidates if c.entity_id == "geo/USA"]

    scope = _stages.RetrievalScope(
        _QUERY,
        _CONTEXT,
        _MockStore(),
        NullTraceSink(),
        [KeepUSA()],
        time.monotonic() + seconds_left,
    )
    assert scope.retain(["geo/USA", "geo/CAN"]) == expected


class TestRunRerankerSources:
    """run_reranker_sources guards, injection, and deadline."""

    def test_only_reranker_sources_run(self):
        store = _MockStore()
        calls = []
        sources = [
            _RecordingSource("primary_src", calls, phase=SourcePhase.RETRIEVE),
            _RecordingSource("reranker_src", calls, phase=SourcePhase.RERANK),
        ]
        candidates = [
            _candidate("geo/USA", sources=[_ev("geo/USA", source_name="reranker_src")])
        ]
        _stages.run_reranker_sources(
            _QUERY,
            _CONTEXT,
            candidates,
            NullTraceSink(),
            sources=sources,
            store=store,
            budget=50,
        )

        assert "reranker_src" in calls
        assert "primary_src" not in calls

    def test_reranker_evidence_appended_to_existing_candidate(self):
        """Evidence is appended for a known entity and dropped for an unknown one."""
        store = _MockStore()
        reranker_ev_known = _ev("geo/USA", source_name="reranker_src", raw_score=0.95)
        reranker_ev_unknown = _ev("geo/ZZZ", source_name="reranker_src", raw_score=0.7)

        sources = [
            _StaticSource(
                "reranker_src",
                [reranker_ev_known, reranker_ev_unknown],
                phase=SourcePhase.RERANK,
            )
        ]
        initial_ev = _ev("geo/USA", source_name="primary_src", raw_score=0.8)
        candidates = [_candidate("geo/USA", sources=[initial_ev])]

        _stages.run_reranker_sources(
            _QUERY,
            _CONTEXT,
            candidates,
            NullTraceSink(),
            sources=sources,
            store=store,
            budget=50,
        )

        assert len(candidates) == 1
        assert len(candidates[0].sources) == 2
        assert candidates[0].sources[-1].source_name == "reranker_src"

    def test_reranker_unknown_entity_silently_dropped(self):
        store = _MockStore()
        sources = [
            _StaticSource(
                "reranker_src",
                [_ev("geo/ZZZ", source_name="reranker_src", raw_score=0.7)],
                phase=SourcePhase.RERANK,
            )
        ]
        initial_ev = _ev("geo/USA", source_name="primary_src", raw_score=0.8)
        candidates = [_candidate("geo/USA", sources=[initial_ev])]
        original_sources_count = len(candidates[0].sources)

        _stages.run_reranker_sources(
            _QUERY,
            _CONTEXT,
            candidates,
            NullTraceSink(),
            sources=sources,
            store=store,
            budget=50,
        )

        assert len(candidates) == 1
        assert len(candidates[0].sources) == original_sources_count

    def test_expired_deadline_runs_no_rerankers(self):
        store = _MockStore()
        calls = []
        sources = [_RecordingSource("reranker_src", calls, phase=SourcePhase.RERANK)]
        candidates = [
            _candidate("geo/USA", sources=[_ev("geo/USA", source_name="src")])
        ]
        past_deadline = time.monotonic() - 1.0

        _stages.run_reranker_sources(
            _QUERY,
            _CONTEXT,
            candidates,
            NullTraceSink(),
            sources=sources,
            store=store,
            budget=50,
            deadline=past_deadline,
        )

        assert not calls, "no reranker should run with an already-expired deadline"


class TestMergeCandidates:
    """merge_candidates dedup, best score, signal aggregation and scores."""

    def test_dedup_by_entity_id_into_one_candidate(self):
        evidence_by_entity = {
            "geo/USA": [
                _ev("geo/USA", source_name="src1", raw_score=0.9),
                _ev("geo/USA", source_name="src2", raw_score=0.8),
                _ev("geo/USA", source_name="src3", raw_score=0.7),
            ]
        }
        candidates = _stages.merge_candidates(evidence_by_entity)

        assert len(candidates) == 1
        assert candidates[0].entity_id == "geo/USA"
        assert len(candidates[0].sources) == 3

    def test_best_fields_from_highest_raw_score_evidence(self):
        evidence_by_entity = {
            "geo/USA": [
                _ev("geo/USA", source_name="low_src", raw_score=0.5, rank=3),
                _ev("geo/USA", source_name="high_src", raw_score=0.95, rank=1),
                _ev("geo/USA", source_name="mid_src", raw_score=0.7, rank=2),
            ]
        }
        candidates = _stages.merge_candidates(evidence_by_entity)

        retrieval = candidates[0].retrieval
        assert retrieval.best_source == "high_src"
        assert retrieval.best_rank == 1
        assert retrieval.best_raw_score == pytest.approx(0.95)

    def test_signals_aggregate_last_writer_wins(self):
        evidence_by_entity = {
            "geo/USA": [
                _ev(
                    "geo/USA",
                    source_name="src1",
                    signals={"overlap": 0.1, "only_a": 0.5},
                ),
                _ev(
                    "geo/USA",
                    source_name="src2",
                    signals={"overlap": 0.9, "only_b": 0.3},
                ),
            ]
        }
        candidates = _stages.merge_candidates(evidence_by_entity)

        signals = candidates[0].retrieval.signals
        assert signals["overlap"] == pytest.approx(0.9)
        assert signals["only_a"] == pytest.approx(0.5)
        assert signals["only_b"] == pytest.approx(0.3)

    def test_placeholder_score_when_best_raw_score_is_none(self):
        """With every raw_score None, the score is DEFAULT_FALLBACK_SCORE."""
        evidence_by_entity = {
            "geo/USA": [
                _ev("geo/USA", source_name="src1", raw_score=None),
            ]
        }
        candidates = _stages.merge_candidates(evidence_by_entity)

        scores = candidates[0].scores
        assert scores.raw_score == pytest.approx(DEFAULT_FALLBACK_SCORE)
        assert scores.calibrated_score == pytest.approx(DEFAULT_FALLBACK_SCORE)

    def test_placeholder_score_when_raw_score_above_one(self):
        """raw_score above 1.0 is preserved and the calibrated score is capped at 1.0."""
        evidence_by_entity = {
            "geo/USA": [
                _ev("geo/USA", source_name="src1", raw_score=2.5),
            ]
        }
        candidates = _stages.merge_candidates(evidence_by_entity)

        scores = candidates[0].scores
        assert scores.raw_score == pytest.approx(2.5)
        assert scores.calibrated_score == pytest.approx(1.0)

    def test_empty_input_returns_empty_list(self):
        candidates = _stages.merge_candidates({})

        assert candidates == []


class TestAddEvidenceToCandidates:
    """add_evidence_to_candidates injection and guards."""

    def test_unknown_entity_id_silently_dropped(self):
        initial_ev = _ev("geo/USA", source_name="src", raw_score=0.8)
        candidates = [_candidate("geo/USA", sources=[initial_ev])]

        unknown_ev = _ev("geo/ZZZ", source_name="reranker", raw_score=0.9)
        _stages.add_evidence_to_candidates([unknown_ev], candidates)

        assert len(candidates) == 1
        assert len(candidates[0].sources) == 1

    def test_evidence_appended_to_matching_candidate(self):
        initial_ev = _ev("geo/USA", source_name="primary_src", raw_score=0.8)
        candidates = [_candidate("geo/USA", sources=[initial_ev])]

        new_ev = _ev("geo/USA", source_name="reranker", raw_score=0.85)
        _stages.add_evidence_to_candidates([new_ev], candidates)

        assert len(candidates[0].sources) == 2
        assert candidates[0].sources[0].source_name == "primary_src"
        assert candidates[0].sources[1].source_name == "reranker"

    def test_signals_merge_new_over_old(self):
        """signals = {**old, **new_ev.signals}, so new values override old."""
        initial_ev = _ev(
            "geo/USA",
            source_name="src",
            raw_score=0.8,
            signals={"overlap": 0.1, "only_old": 0.5},
        )
        candidates = [
            _candidate(
                "geo/USA",
                sources=[initial_ev],
                signals={"overlap": 0.1, "only_old": 0.5},
            )
        ]

        new_ev = _ev(
            "geo/USA",
            source_name="reranker",
            raw_score=0.85,
            signals={"overlap": 0.9, "only_new": 0.3},
        )
        _stages.add_evidence_to_candidates([new_ev], candidates)

        merged = candidates[0].retrieval.signals
        assert merged["overlap"] == pytest.approx(0.9)  # new wins
        assert merged["only_old"] == pytest.approx(0.5)  # old survives
        assert merged["only_new"] == pytest.approx(0.3)  # new survives

    def test_best_score_updated_when_strictly_better(self):
        initial_ev = _ev("geo/USA", source_name="primary_src", raw_score=0.7, rank=2)
        candidates = [
            _candidate(
                "geo/USA",
                sources=[initial_ev],
                best_raw_score=0.7,
                best_source="primary_src",
                best_rank=2,
            )
        ]

        better_ev = _ev("geo/USA", source_name="reranker", raw_score=0.95, rank=1)
        _stages.add_evidence_to_candidates([better_ev], candidates)

        retrieval = candidates[0].retrieval
        assert retrieval.best_source == "reranker"
        assert retrieval.best_rank == 1
        assert retrieval.best_raw_score == pytest.approx(0.95)

    def test_best_score_not_updated_when_not_better(self):
        initial_ev = _ev("geo/USA", source_name="primary_src", raw_score=0.9, rank=1)
        candidates = [
            _candidate(
                "geo/USA",
                sources=[initial_ev],
                best_raw_score=0.9,
                best_source="primary_src",
                best_rank=1,
            )
        ]

        weaker_ev = _ev("geo/USA", source_name="reranker", raw_score=0.6, rank=5)
        _stages.add_evidence_to_candidates([weaker_ev], candidates)

        retrieval = candidates[0].retrieval
        assert retrieval.best_source == "primary_src"
        assert retrieval.best_rank == 1
        assert retrieval.best_raw_score == pytest.approx(0.9)

    def test_best_score_not_updated_when_new_raw_score_is_none(self):
        """ev.raw_score=None keeps the prior best_* fields and still merges signals."""
        initial_ev = _ev(
            "geo/USA",
            source_name="primary_src",
            raw_score=0.8,
            rank=1,
            signals={"old_sig": 0.5},
        )
        candidates = [
            _candidate(
                "geo/USA",
                sources=[initial_ev],
                best_raw_score=0.8,
                best_source="primary_src",
                best_rank=1,
                signals={"old_sig": 0.5},
            )
        ]

        none_ev = _ev(
            "geo/USA",
            source_name="reranker",
            raw_score=None,
            signals={"new_sig": 0.7},
        )
        _stages.add_evidence_to_candidates([none_ev], candidates)

        retrieval = candidates[0].retrieval
        assert retrieval.best_source == "primary_src"
        assert retrieval.best_rank == 1
        assert retrieval.best_raw_score == pytest.approx(0.8)
        assert retrieval.signals["new_sig"] == pytest.approx(0.7)
