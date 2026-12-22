"""Tracing is lazy on the default sink without changing observable events."""

from importlib.resources import files
from pathlib import Path
from traceback import format_exc
from unittest.mock import patch

import pytest

from resolvekit import Resolver
from resolvekit.core.explain.events import EventType, TraceEvent
from resolvekit.core.explain.sink import MemoryTraceSink, NullTraceSink
from resolvekit.core.model import (
    Candidate,
    CandidateEvidence,
    MatchTier,
    NormalizedText,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionStatus,
    RetrievalSummary,
    ScoreSummary,
)
from resolvekit.packs.geo.decision import GeoDecisionPolicy
from resolvekit.packs.geo.extractor import GEO_HIERARCHY_RANK
from resolvekit.packs.geo.features import GeoFeaturesV1

_DATA = Path(str(files("resolvekit") / "_data" / "geo"))
_PATHS = [_DATA / module for module in ("countries", "regions", "continents")]


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("France", ResolutionStatus.RESOLVED),
        ("Congo", ResolutionStatus.AMBIGUOUS),
        ("Frnace", ResolutionStatus.RESOLVED),
        ("zzzzzzzzzz", ResolutionStatus.NO_MATCH),
    ],
)
def test_default_sink_constructs_no_events(monkeypatch, text, status):
    calls = []
    original = TraceEvent.__init__

    def observe(self, **kwargs):
        calls.append(kwargs["event_type"])
        original(self, **kwargs)

    monkeypatch.setattr(TraceEvent, "__init__", observe)
    with Resolver.from_datapacks(
        datapack_paths=_PATHS, warm=False, cache_size=0
    ) as resolver:
        result = resolver.resolve(text, as_result=True)
    assert result.status is status
    assert calls == []


def _village(entity_id, score):
    return Candidate(
        entity_id=entity_id,
        sources=[
            CandidateEvidence(
                entity_id=entity_id,
                source_name="geo_exact_name",
                raw_score=score,
                matched_field="name.canonical",
                match_tier=MatchTier.EXACT_NAME,
            )
        ],
        retrieval=RetrievalSummary(best_source="geo_exact_name"),
        scores=ScoreSummary(raw_score=score, calibrated_score=score),
        features=GeoFeaturesV1(hierarchy_rank=GEO_HIERARCHY_RANK["geo.admin5"]),
    )


@pytest.mark.parametrize("enabled", [False, True])
def test_local_name_collision_builds_event_only_for_live_sink(enabled):
    sink = MemoryTraceSink() if enabled else NullTraceSink()
    query = Query(
        raw_text="Springfield",
        normalized=NormalizedText(original="Springfield", normalized="springfield"),
    )
    # The score gap is wide, so only the collision branch can return AMBIGUOUS.
    candidates = [_village("geo/A", 0.95), _village("geo/B", 0.75)]

    with patch.object(
        TraceEvent, "__init__", autospec=True, side_effect=TraceEvent.__init__
    ) as built:
        result = GeoDecisionPolicy().decide(
            query, ResolutionContext(), candidates, sink
        )

    assert result.status is ResolutionStatus.AMBIGUOUS
    assert built.call_count == int(enabled)
    if enabled:
        [event] = sink.get_events()
        assert event.event_type is EventType.DECIDED
        assert event.data == {"status": "ambiguous"}


@pytest.mark.parametrize("stage", ["router", "source"])
@pytest.mark.parametrize("enabled", [False, True])
def test_failure_formats_traceback_only_for_live_sink(stage, enabled):
    class ObservedError(ValueError):
        calls = 0

        def __str__(self):
            self.calls += 1
            return super().__str__()

    error = ObservedError("test failure")
    sink = MemoryTraceSink()
    with Resolver.from_datapacks(
        datapack_paths=_PATHS, trace=sink if enabled else False, warm=False
    ) as resolver:
        runner = resolver._runner
        failing_object, method = (
            (runner._router, "route")
            if stage == "router"
            else (runner._runners["geo"]._sources[0], "generate")
        )
        with (
            patch.object(failing_object, method, side_effect=error),
            patch("traceback.format_exc", wraps=format_exc) as formatted,
        ):
            result = resolver.resolve("France", as_result=True)

    assert result.status is ResolutionStatus.ERROR
    assert result.reasons == (ReasonCode.INTERNAL_ERROR,)
    assert formatted.call_count == int(enabled)
    events = [
        event for event in sink.get_events() if event.event_type is EventType.ERROR
    ]
    if enabled:
        assert events[0].data["error_type"] == "ObservedError"
        assert events[0].data["error"] == "test failure"
        assert "ObservedError: test failure" in events[0].data["traceback"]
        assert error.calls > 0
    else:
        assert events == []
        assert error.calls == 0


@pytest.mark.parametrize("truthy", [True, False])
def test_null_sink_subclass_and_explanation_preserve_enabled_event_order(truthy):
    class RecordingNullSink(NullTraceSink):
        def __init__(self):
            self.events = []

        def __bool__(self):
            return truthy

        def emit(self, event):
            self.events.append(event)

    sink = RecordingNullSink()
    with Resolver.from_datapacks(
        datapack_paths=_PATHS, trace=sink, warm=False, cache_size=0
    ) as resolver:
        assert resolver.resolve_id("France") == "country/FRA"
        expected = list(sink.events)
        assert [
            x.event_type
            for x in expected
            if x.event_type is not EventType.QUERY_NORMALIZED
        ] == [
            EventType.DECIDED,
            EventType.CANDIDATES_GENERATED,
            EventType.CANDIDATES_GENERATED,
            EventType.CANDIDATES_MERGED,
            EventType.CANDIDATES_GENERATED,
            EventType.FEATURES_EXTRACTED,
            EventType.SCORED,
            EventType.DECIDED,
            EventType.DECIDED,
        ]
        explained = resolver.resolve_explained("France", verbosity="full")

    assert sink.events == expected
    assert [e.model_dump(exclude={"timestamp"}) for e in expected] == [
        {key: value for key, value in e.items() if key != "timestamp"}
        for e in explained.scorecard.trace_events
    ]


def test_trace_consumer_cannot_change_routing():
    class MutatingSink(NullTraceSink):
        def emit(self, event):
            if "target_packs" in event.data:
                event.data["target_packs"].clear()

    with Resolver.from_datapacks(
        datapack_paths=_PATHS, trace=MutatingSink(), warm=False
    ) as resolver:
        assert resolver.resolve_id("France") == "country/FRA"
