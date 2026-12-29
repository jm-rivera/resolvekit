"""Tests for scorecard data models, builder, and renderers."""

import json

import pytest
from pydantic import ValidationError

from resolvekit.core.explain import (
    CandidateScorecard,
    ConstraintSummary,
    JSONRenderer,
    MarkdownRenderer,
    PipelineTiming,
    Scorecard,
    ScorecardBuilder,
    ScorecardRenderer,
    SourceContribution,
    TextRenderer,
    Verbosity,
    get_renderer,
)
from resolvekit.core.explain.events import EventType, TraceEvent
from resolvekit.core.model import (
    Candidate,
    CandidateEvidence,
    CandidateEvidenceSummary,
    CandidateSummary,
    ConstraintOutcome,
    MatchTier,
    NormalizedText,
    Query,
    ReasonCode,
    RefinementHint,
    ResolutionResult,
    ResolutionStatus,
    RetrievalSummary,
    ScoreSummary,
    Severity,
)


class TestVerbosityEnum:
    def test_verbosity_values(self):
        assert Verbosity.MINIMAL == "minimal"
        assert Verbosity.STANDARD == "standard"
        assert Verbosity.FULL == "full"

    def test_verbosity_is_str_enum(self):
        assert str(Verbosity.MINIMAL) == "minimal"
        assert f"{Verbosity.STANDARD}" == "standard"


class TestDataModels:
    def test_source_contribution_frozen(self):
        src = SourceContribution(
            name="exact_name",
            matched_field="name.canonical",
            score=1.0,
            signals={"fuzzy_sim": 0.95},
        )
        assert src.name == "exact_name"
        assert src.matched_field == "name.canonical"
        assert src.score == 1.0
        assert src.signals == {"fuzzy_sim": 0.95}

        with pytest.raises(ValidationError):
            src.name = "other"

    def test_constraint_summary_frozen(self):
        con = ConstraintSummary(
            name="geo_type",
            passed=True,
            severity="hard",
        )
        assert con.name == "geo_type"
        assert con.passed is True
        assert con.severity == "hard"

        with pytest.raises(ValidationError):
            con.passed = False

    def test_candidate_scorecard_frozen(self):
        card = CandidateScorecard(
            entity_id="country/USA",
            confidence=0.985,
            rank=1,
            sources=[SourceContribution(name="exact", score=1.0)],
            constraints=[ConstraintSummary(name="type", passed=True)],
            key_features={"exact_hit": True},
        )
        assert card.entity_id == "country/USA"
        assert card.confidence == 0.985
        assert card.rank == 1

    def test_pipeline_timing_frozen(self):
        timing = PipelineTiming(
            generation_ms=10.5,
            constraints_ms=5.2,
            total_ms=25.0,
        )
        assert timing.generation_ms == 10.5
        assert timing.total_ms == 25.0

    def test_scorecard_frozen(self):
        scorecard = Scorecard(
            query_text="United States",
            normalized_text="united states",
            status=ResolutionStatus.RESOLVED,
            entity_id="country/USA",
            confidence=0.985,
            match_tier=MatchTier.EXACT_NAME,
            reasons=[ReasonCode.EXACT_NAME_MATCH],
            refinement_hints=[RefinementHint.COUNTRY],
        )
        assert scorecard.query_text == "United States"
        assert scorecard.status == ResolutionStatus.RESOLVED
        assert scorecard.entity_id == "country/USA"
        assert scorecard.match_tier == MatchTier.EXACT_NAME
        assert scorecard.refinement_hints == [RefinementHint.COUNTRY]


class TestScorecardBuilder:
    def _make_query(self, text: str = "United States") -> Query:
        return Query(
            raw_text=text,
            normalized=NormalizedText(original=text, normalized=text.lower()),
        )

    def _make_resolved_result(
        self,
        entity_id: str = "country/USA",
        confidence: float = 0.985,
    ) -> ResolutionResult:
        return ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id=entity_id,
            confidence=confidence,
            pack_id="geo",
            match_tier=MatchTier.EXACT_NAME,
            reasons=[ReasonCode.EXACT_NAME_MATCH],
            refinement_hints=[RefinementHint.COUNTRY],
            candidates=[
                CandidateSummary(
                    entity_id=entity_id,
                    confidence=confidence,
                    match_tier=MatchTier.EXACT_NAME,
                    top_evidence=[
                        CandidateEvidenceSummary(
                            source_name="geo_exact_name",
                            matched_field="name.canonical",
                        )
                    ],
                    key_features={"exact_name_hit": True, "fts_bm25_norm": 0.892},
                ),
                CandidateSummary(
                    entity_id="country/US-ALT",
                    confidence=0.45,
                ),
            ],
        )

    def _make_no_match_result(self) -> ResolutionResult:
        return ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            reasons=[ReasonCode.NO_CANDIDATES],
        )

    def test_build_minimal_verbosity(self):
        builder = ScorecardBuilder(verbosity=Verbosity.MINIMAL)
        query = self._make_query()
        result = self._make_resolved_result()

        scorecard = builder.build(query, result)

        assert scorecard.query_text == "United States"
        assert scorecard.status == ResolutionStatus.RESOLVED
        assert scorecard.entity_id == "country/USA"
        assert scorecard.confidence == 0.985
        assert scorecard.match_tier == MatchTier.EXACT_NAME
        assert scorecard.refinement_hints == [RefinementHint.COUNTRY]

        assert scorecard.alternatives == []

        assert scorecard.winner is not None
        assert scorecard.winner.entity_id == "country/USA"
        assert scorecard.winner.confidence == 0.985
        assert scorecard.winner.sources == []
        assert scorecard.winner.key_features == {}
        assert scorecard.winner.evidence_text == []
        assert scorecard.primary_source == "geo_exact_name"

    def test_build_standard_verbosity(self):
        builder = ScorecardBuilder(verbosity=Verbosity.STANDARD)
        query = self._make_query()
        result = self._make_resolved_result()

        scorecard = builder.build(query, result)

        assert len(scorecard.alternatives) >= 1
        assert scorecard.alternatives[0].entity_id == "country/US-ALT"

        assert scorecard.winner is not None
        assert len(scorecard.winner.sources) >= 1
        assert scorecard.winner.sources[0].name == "geo_exact_name"
        assert scorecard.pack_id == "geo"

        assert scorecard.winner.key_features.get("exact_name_hit") is True
        assert "name" in scorecard.winner.evidence_text[0]

    def test_build_full_verbosity_with_trace(self):
        builder = ScorecardBuilder(verbosity=Verbosity.FULL)
        query = self._make_query()
        result = self._make_resolved_result()

        trace_events = [
            TraceEvent(
                event_type=EventType.QUERY_NORMALIZED,
                data={"normalized": "united states"},
            ),
            TraceEvent(
                event_type=EventType.CANDIDATES_GENERATED,
                source="geo_exact_name",
                data={"count": 1},
            ),
        ]

        scorecard = builder.build(query, result, trace_events=trace_events)

        assert len(scorecard.trace_events) == 2
        assert scorecard.trace_events[0]["event_type"] == "query_normalized"
        assert scorecard.trace_events[1]["source"] == "geo_exact_name"

        assert scorecard.timing is not None

    def test_build_full_verbosity_with_decision_before_scoring(self):
        """A DECIDED event just before SCORED must not give a negative ``decision_ms``.

        Concurrent sources can interleave events, and PipelineTiming rejects negative
        values.
        """
        from datetime import datetime, timedelta

        builder = ScorecardBuilder(verbosity=Verbosity.FULL)
        query = self._make_query()
        result = self._make_resolved_result()

        base = datetime(2026, 4, 23, 12, 0, 0)
        trace_events = [
            TraceEvent(
                event_type=EventType.CANDIDATES_GENERATED,
                source="geo_exact_name",
                data={"count": 1},
                timestamp=base,
            ),
            # DECIDED arrives just before SCORED
            TraceEvent(
                event_type=EventType.DECIDED,
                data={},
                timestamp=base + timedelta(microseconds=500),
            ),
            TraceEvent(
                event_type=EventType.SCORED,
                data={},
                timestamp=base + timedelta(microseconds=1000),
            ),
        ]

        scorecard = builder.build(query, result, trace_events=trace_events)

        assert scorecard.timing is not None
        assert scorecard.timing.decision_ms == 0.0

    def test_build_with_full_candidates(self):
        builder = ScorecardBuilder(verbosity=Verbosity.STANDARD)
        query = self._make_query()
        result = self._make_resolved_result()

        full_candidate = Candidate(
            entity_id="country/USA",
            sources=[
                CandidateEvidence(
                    entity_id="country/USA",
                    source_name="geo_exact_name",
                    raw_score=1.0,
                    matched_field="label",
                    matched_value="United States",
                    signals={"exact_match": 1.0},
                    match_tier=MatchTier.EXACT_NAME,
                ),
                CandidateEvidence(
                    entity_id="country/USA",
                    source_name="geo_fts",
                    raw_score=0.892,
                    matched_field="name.all",
                    match_tier=MatchTier.FTS,
                ),
            ],
            retrieval=RetrievalSummary(best_source="geo_exact_name", best_rank=1),
            scores=ScoreSummary(raw_score=5.2, calibrated_score=0.985),
            constraint_outcomes=[
                ConstraintOutcome(
                    constraint_name="geo_type",
                    passed=True,
                    severity=Severity.HARD,
                ),
                ConstraintOutcome(
                    constraint_name="geo_containment",
                    passed=True,
                    severity=Severity.SOFT,
                ),
            ],
        )

        scorecard = builder.build(query, result, candidates=[full_candidate])

        assert scorecard.winner is not None
        assert len(scorecard.winner.sources) == 2
        assert scorecard.winner.sources[0].score == 1.0
        assert scorecard.winner.sources[0].signals == {"exact_match": 1.0}
        # A source outside the package may use its own field name.
        assert '"United States"' in scorecard.winner.evidence_text[0]

        assert len(scorecard.winner.constraints) == 2
        assert scorecard.winner.constraints[0].name == "geo_type"
        assert scorecard.winner.constraints[0].passed is True

    def test_build_no_match(self):
        builder = ScorecardBuilder(verbosity=Verbosity.STANDARD)
        query = self._make_query("XYZ Not Found")
        result = self._make_no_match_result()

        scorecard = builder.build(query, result)

        assert scorecard.status == ResolutionStatus.NO_MATCH
        assert scorecard.entity_id is None
        assert scorecard.winner is None
        assert ReasonCode.NO_CANDIDATES in scorecard.reasons

    def test_max_alternatives_limit(self):
        builder = ScorecardBuilder(verbosity=Verbosity.STANDARD)

        result = ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id="entity/1",
            confidence=0.9,
            candidates=[
                CandidateSummary(entity_id=f"entity/{i}", confidence=0.9 - i * 0.1)
                for i in range(1, 9)
            ],
        )
        query = self._make_query()

        scorecard = builder.build(query, result)

        assert len(scorecard.alternatives) == 5

    def test_extract_key_features_prioritization(self):
        builder = ScorecardBuilder(verbosity=Verbosity.STANDARD)

        features = {
            "schema_version": "1.0",  # Should be excluded
            "is_exact_match": True,  # High priority - True bool
            "is_fuzzy": False,  # Low priority - False bool
            "confidence_score": 0.95,  # Medium priority
            "match_count": 0.001,  # Low magnitude
            "none_value": None,  # Should be excluded
            **{f"extra_{i}": 0.5 for i in range(8)},
        }

        key_features = builder._extract_key_features(features)

        assert "schema_version" not in key_features
        assert "none_value" not in key_features
        assert "is_exact_match" in key_features
        assert "is_fuzzy" in key_features
        assert "match_count" not in key_features
        assert len(key_features) == 8

    def test_pack_id_preserved(self):
        builder = ScorecardBuilder(verbosity=Verbosity.MINIMAL)
        query = self._make_query()
        result = self._make_resolved_result()

        scorecard = builder.build(query, result, pack_id="geo")

        assert scorecard.pack_id == "geo"

    def test_source_contribution_matched_value_from_full_candidate(self):
        builder = ScorecardBuilder(verbosity=Verbosity.STANDARD)
        query = self._make_query()
        result = self._make_resolved_result()

        full_candidate = Candidate(
            entity_id="country/USA",
            sources=[
                CandidateEvidence(
                    entity_id="country/USA",
                    source_name="geo_fts",
                    raw_score=0.85,
                    matched_field="fts",
                    matched_value="united states",
                    signals={"bm25_raw": -3.2},
                    match_tier=MatchTier.FTS,
                ),
            ],
            retrieval=RetrievalSummary(best_source="geo_fts", best_rank=1),
            scores=ScoreSummary(raw_score=0.85, calibrated_score=0.985),
        )

        scorecard = builder.build(query, result, candidates=[full_candidate])

        assert scorecard.winner is not None
        assert scorecard.winner.sources[0].matched_value == "united states"

    def test_source_contribution_matched_value_from_summary(self):
        """SourceContribution.matched_value falls back to summary.top_evidence."""
        builder = ScorecardBuilder(verbosity=Verbosity.STANDARD)
        query = self._make_query()
        result = ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id="country/USA",
            confidence=0.985,
            candidates=[
                CandidateSummary(
                    entity_id="country/USA",
                    confidence=0.985,
                    top_evidence=[
                        CandidateEvidenceSummary(
                            source_name="geo_fts",
                            matched_field="fts",
                            matched_value="united states",
                        )
                    ],
                )
            ],
        )

        scorecard = builder.build(query, result)

        assert scorecard.winner is not None
        assert scorecard.winner.sources[0].matched_value == "united states"


class TestTextRenderer:
    def _make_scorecard(self) -> Scorecard:
        return Scorecard(
            query_text="United States",
            normalized_text="united states",
            status=ResolutionStatus.RESOLVED,
            entity_id="country/USA",
            confidence=0.985,
            reasons=[ReasonCode.EXACT_NAME_MATCH],
            primary_source="geo_exact_name",
            winner=CandidateScorecard(
                entity_id="country/USA",
                confidence=0.985,
                rank=1,
                sources=[
                    SourceContribution(
                        name="geo_exact_name",
                        matched_field="name.canonical",
                        score=1.0,
                    )
                ],
                key_features={"exact_name_hit": True, "fts_bm25_norm": 0.892},
                constraints=[
                    ConstraintSummary(name="geo_type", passed=True),
                ],
            ),
            alternatives=[
                CandidateScorecard(
                    entity_id="country/US-ALT",
                    confidence=0.45,
                    rank=2,
                )
            ],
        )

    def test_render_resolved(self):
        renderer = TextRenderer()
        scorecard = self._make_scorecard()

        output = renderer.render(scorecard)

        assert "Resolution Scorecard" in output
        assert 'Query: "United States"' in output
        assert "Status: RESOLVED" in output
        assert "Entity: country/USA" in output
        assert "Confidence: 98.5%" in output
        assert "exact_name_match" in output

    def test_render_includes_match_details(self):
        renderer = TextRenderer()
        scorecard = self._make_scorecard()

        output = renderer.render(scorecard)

        assert "Match Details:" in output
        assert "Primary Source: geo_exact_name" in output
        assert "Sources:" in output
        assert "geo_exact_name" in output
        assert "name.canonical" in output
        assert "Key Features:" in output
        assert "exact_name_hit" in output

    def test_render_includes_alternatives(self):
        renderer = TextRenderer()
        scorecard = self._make_scorecard()

        output = renderer.render(scorecard)

        assert "Alternatives (1):" in output
        assert "country/US-ALT" in output
        assert "45.0%" in output

    def test_render_no_match(self):
        renderer = TextRenderer()
        scorecard = Scorecard(
            query_text="XYZ",
            normalized_text="xyz",
            status=ResolutionStatus.NO_MATCH,
            reasons=[ReasonCode.NO_CANDIDATES],
        )

        output = renderer.render(scorecard)

        assert "Status: NO_MATCH" in output
        assert "Entity:" not in output
        assert "Match Details:" not in output

    def test_render_with_constraints(self):
        renderer = TextRenderer()
        scorecard = self._make_scorecard()

        output = renderer.render(scorecard)

        assert "Constraints:" in output
        assert "geo_type: PASS" in output


class TestMarkdownRenderer:
    def _make_scorecard(self) -> Scorecard:
        return Scorecard(
            query_text="United States",
            normalized_text="united states",
            status=ResolutionStatus.RESOLVED,
            entity_id="country/USA",
            confidence=0.985,
            reasons=[ReasonCode.EXACT_NAME_MATCH],
            winner=CandidateScorecard(
                entity_id="country/USA",
                confidence=0.985,
                rank=1,
                sources=[
                    SourceContribution(
                        name="geo_exact_name",
                        matched_field="name.canonical",
                        score=1.0,
                    )
                ],
                key_features={"exact_name_hit": True},
            ),
            alternatives=[
                CandidateScorecard(
                    entity_id="country/US-ALT",
                    confidence=0.45,
                    rank=2,
                )
            ],
        )

    def test_render_markdown_format(self):
        renderer = MarkdownRenderer()
        scorecard = self._make_scorecard()

        output = renderer.render(scorecard)

        assert "# Resolution Scorecard" in output
        assert "## Match Details" in output
        assert "## Alternatives" in output

    def test_render_markdown_tables(self):
        renderer = MarkdownRenderer()
        scorecard = self._make_scorecard()

        output = renderer.render(scorecard)

        assert "| Rank | Entity | Confidence |" in output
        assert "|------|--------|------------|" in output
        assert "| 2 | `country/US-ALT` | 45.0% |" in output

    def test_render_markdown_code_formatting(self):
        renderer = MarkdownRenderer()
        scorecard = self._make_scorecard()

        output = renderer.render(scorecard)

        assert "`country/USA`" in output
        assert "`geo_exact_name`" in output


class TestJSONRenderer:
    def _make_scorecard(self) -> Scorecard:
        return Scorecard(
            query_text="United States",
            normalized_text="united states",
            status=ResolutionStatus.RESOLVED,
            entity_id="country/USA",
            confidence=0.985,
            reasons=[ReasonCode.EXACT_NAME_MATCH],
        )

    def test_render_valid_json(self):
        renderer = JSONRenderer()
        scorecard = self._make_scorecard()

        output = renderer.render(scorecard)

        data = json.loads(output)
        assert data["query_text"] == "United States"
        assert data["status"] == "resolved"
        assert data["entity_id"] == "country/USA"

    def test_render_compact_json(self):
        renderer = JSONRenderer(indent=None)
        scorecard = self._make_scorecard()

        output = renderer.render(scorecard)

        assert "\n" not in output

    def test_render_indented_json(self):
        renderer = JSONRenderer(indent=2)
        scorecard = self._make_scorecard()

        output = renderer.render(scorecard)

        assert "\n" in output


class TestGetRenderer:
    def test_get_text_renderer(self):
        renderer = get_renderer("text")
        assert isinstance(renderer, TextRenderer)

    def test_get_markdown_renderer(self):
        renderer = get_renderer("markdown")
        assert isinstance(renderer, MarkdownRenderer)

        renderer = get_renderer("md")
        assert isinstance(renderer, MarkdownRenderer)

    def test_get_json_renderer(self):
        renderer = get_renderer("json")
        assert isinstance(renderer, JSONRenderer)

    def test_case_insensitive(self):
        assert isinstance(get_renderer("TEXT"), TextRenderer)
        assert isinstance(get_renderer("Markdown"), MarkdownRenderer)
        assert isinstance(get_renderer("JSON"), JSONRenderer)

    def test_unknown_format_raises(self):
        with pytest.raises(ValueError) as exc_info:
            get_renderer("xml")

        assert "Unknown format" in str(exc_info.value)
        assert "xml" in str(exc_info.value)


@pytest.mark.parametrize("entity_id", [None, "country/DEU"])
@pytest.mark.parametrize("sources", [[], [SourceContribution(name="geo_fts")]])
def test_every_readable_form_has_the_same_header(sources, entity_id):
    # The confidence of a near miss is that of a candidate, not of the answer.
    # The source that decided the match need not be the first one listed.
    card = Scorecard(
        query_text="Germny",
        normalized_text="germny",
        status=ResolutionStatus.RESOLVED if entity_id else ResolutionStatus.NO_MATCH,
        entity_id=entity_id,
        confidence=0.947,
        match_tier=MatchTier.FUZZY,
        reasons=[ReasonCode.BELOW_CONFIDENCE_THRESHOLD],
        refinement_hints=[RefinementHint.COUNTRY],
        primary_source="geo_symspell",
        winner=CandidateScorecard(entity_id="country/DEU", rank=1, sources=sources),
        pack_id="geo",
        matcher_answers=["house_style: no answer"],
        applied_rules=["min_tier refused country/DEU."],
    )
    header = {
        "Query": "Germny",
        "Normalized": "germny",
        "Status": "resolved" if entity_id else "no_match",
        "Reasons": "below_confidence_threshold",
        "Matcher Answers": "house_style: no answer",
        "Rule Applied": "min_tier refused country/DEU.",
        "Primary Source": "geo_symspell",
        "Pack": "geo",
        "Match Tier": "fuzzy",
        "Refinement Hints": "country",
    }
    if entity_id:
        header |= {"Entity": entity_id, "Confidence": "94.7%"}
    for output in (card.as_text(), card.as_markdown(), card._repr_html_()):
        lines = output.splitlines()
        for label, value in header.items():
            [line] = [line for line in lines if label in line]
            assert value.lower() in line.lower()
        if entity_id is None:
            assert "Entity" not in output
            assert "Confidence" not in output


def test_markdown_escapes_stored_and_typed_text():
    name = "a <b>*x*</b> __y__ z_z"
    card = Scorecard(
        query_text=name,
        normalized_text="tick ` tock",
        status=ResolutionStatus.RESOLVED,
        entity_id="own/`1`",
        winner=CandidateScorecard(
            entity_id="own/`1`",
            rank=1,
            sources=[SourceContribution(name="my`source", matched_value=name)],
            evidence_text=[f'matched name "{name}" exactly'],
        ),
    )
    lines = card.as_markdown().splitlines()
    escaped = r"a \<b\>\*x\*\</b\> \_\_y\_\_ z_z"
    assert f'- **Query:** "{escaped}"' in lines
    assert r'- **Normalized:** "tick \` tock"' in lines
    assert "- **Entity:** `` own/`1` ``" in lines
    assert f'- ``my`source`` matched "{escaped}"' in lines
    assert f'- matched name "{escaped}" exactly' in lines


class TestScorecardRendererProtocol:
    def test_all_renderers_implement_protocol(self):
        renderers: list[ScorecardRenderer] = [
            TextRenderer(),
            MarkdownRenderer(),
            JSONRenderer(),
        ]

        scorecard = Scorecard(
            query_text="test",
            normalized_text="test",
            status=ResolutionStatus.NO_MATCH,
        )

        for renderer in renderers:
            output = renderer.render(scorecard)
            assert isinstance(output, str)
            assert len(output) > 0


@pytest.mark.parametrize("qualified_detail", [False, True])
def test_scorecard_does_not_assign_shared_id_evidence_to_the_wrong_pack(
    qualified_detail,
):
    candidate = Candidate(
        entity_id="same/0",
        sources=[
            CandidateEvidence(
                entity_id="same/0",
                source_name="full_org",
                raw_score=1.0,
                match_tier=MatchTier.FALLBACK,
            )
        ],
        retrieval=RetrievalSummary(best_source="full_org", best_rank=1),
        scores=ScoreSummary(raw_score=1.0, calibrated_score=0.9),
    )
    if qualified_detail:
        candidate._set_origin_pack_id("org")

    org_summary = CandidateSummary(
        entity_id="same/0",
        pack_id="org",
        top_evidence=(CandidateEvidenceSummary(source_name="summary_org"),),
    )
    geo_summary = CandidateSummary(
        entity_id="same/0",
        pack_id="geo",
        top_evidence=(CandidateEvidenceSummary(source_name="summary_geo"),),
    )
    ambiguous = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS, candidates=(org_summary, geo_summary)
    )
    builder = ScorecardBuilder()
    card = builder.build(None, ambiguous, candidates=[candidate])
    assert [a.sources[0].name for a in card.alternatives] == [
        "full_org" if qualified_detail else "summary_org",
        "summary_geo",
    ]

    # The winner has no summary. The only visible summary and full detail are
    # for the same ID in a different pack.
    resolved = ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id="same/0",
        pack_id="geo",
        candidates=(org_summary,),
    )
    card = builder.build(None, resolved, candidates=[candidate], pack_id="org")
    assert card.pack_id == "geo"
    assert card.primary_source is None
    assert card.winner is not None
    assert card.winner.sources == []
    (alternative,) = card.alternatives
    assert alternative.sources[0].name == (
        "full_org" if qualified_detail else "summary_org"
    )
