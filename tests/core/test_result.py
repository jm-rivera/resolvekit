"""Tests for ResolutionResult and related models."""

import pytest
from pydantic import ValidationError

from resolvekit.core.model.result import (
    CandidateEvidenceSummary,
    CandidateSummary,
    ReasonCode,
    ResolutionResult,
    ResolutionResultList,
    ResolutionStatus,
)


class TestResolutionStatus:
    def test_status_values(self):
        from resolvekit.core.model.result import ResolutionStatus

        assert ResolutionStatus.RESOLVED == "resolved"
        assert ResolutionStatus.AMBIGUOUS == "ambiguous"
        assert ResolutionStatus.NO_MATCH == "no_match"
        assert ResolutionStatus.ERROR == "error"


class TestReasonCode:
    def test_reason_code_values(self):
        from resolvekit.core.model.result import ReasonCode

        assert ReasonCode.NO_CANDIDATES == "no_candidates"
        assert ReasonCode.EXACT_CODE_MATCH == "exact_code_match"
        assert ReasonCode.AMBIGUOUS_LOW_GAP == "ambiguous_low_gap"
        assert ReasonCode.BELOW_THRESHOLD == "below_threshold"
        assert ReasonCode.INVALID_QUERY == "invalid_query"
        assert ReasonCode.AMBIGUOUS_DOMAIN_COLLISION == "ambiguous_domain_collision"
        assert ReasonCode.CONTEXT_PARENT_CONFLICT == "context_parent_conflict"


class TestMatchTier:
    def test_match_tier_values(self):
        from resolvekit.core.model.result import MatchTier

        assert MatchTier.EXACT_CODE == "exact_code"
        assert MatchTier.EXACT_NAME == "exact_name"
        assert MatchTier.ACRONYM == "acronym"
        assert MatchTier.FTS == "fts"
        assert MatchTier.FUZZY == "fuzzy"
        assert MatchTier.FALLBACK == "fallback"


class TestCandidateSummary:
    def test_create_candidate_summary(self):
        from resolvekit.core.model.result import (
            CandidateEvidenceSummary,
            CandidateSummary,
            MatchTier,
        )

        cs = CandidateSummary(
            entity_id="country/USA",
            score=0.95,
            top_evidence=[
                CandidateEvidenceSummary(
                    source_name="exact_code", matched_field="code.iso2"
                )
            ],
            key_features={"exact_code_hit": True},
            canonical_name="United States of America",
            entity_type="geo.country",
            pack_id="geo",
            match_tier=MatchTier.EXACT_CODE,
        )
        assert cs.entity_id == "country/USA"
        assert cs.score == 0.95
        assert len(cs.top_evidence) == 1
        assert cs.key_features["exact_code_hit"] is True
        assert cs.canonical_name == "United States of America"
        assert cs.entity_type == "geo.country"
        assert cs.pack_id == "geo"
        assert cs.match_tier == MatchTier.EXACT_CODE


class TestResolutionResult:
    def test_create_resolved_result(self):
        from resolvekit.core.model.result import (
            CandidateSummary,
            MatchTier,
            ReasonCode,
            ResolutionResult,
            ResolutionStatus,
        )

        result = ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id="country/USA",
            score=0.97,
            pack_id="geo",
            match_tier=MatchTier.EXACT_CODE,
            candidates=[
                CandidateSummary(entity_id="country/USA", score=0.97),
            ],
            reasons=[ReasonCode.EXACT_CODE_MATCH],
        )
        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "country/USA"
        assert result.score == 0.97
        assert result.pack_id == "geo"
        assert result.match_tier == MatchTier.EXACT_CODE
        assert ReasonCode.EXACT_CODE_MATCH in result.reasons

    def test_create_no_match_result(self):
        from resolvekit.core.model.result import (
            ReasonCode,
            ResolutionResult,
            ResolutionStatus,
        )

        result = ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            reasons=[ReasonCode.NO_CANDIDATES],
        )
        assert result.status == ResolutionStatus.NO_MATCH
        assert result.entity_id is None
        assert result.score is None
        assert result.entity is None

    def test_create_ambiguous_result(self):
        from resolvekit.core.model.result import (
            CandidateSummary,
            ReasonCode,
            ResolutionResult,
            ResolutionStatus,
        )

        result = ResolutionResult(
            status=ResolutionStatus.AMBIGUOUS,
            candidates=[
                CandidateSummary(entity_id="city/Paris_FR", score=0.75),
                CandidateSummary(entity_id="city/Paris_TX", score=0.72),
            ],
            reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
        )
        assert result.status == ResolutionStatus.AMBIGUOUS
        assert len(result.candidates) == 2
        assert result.entity_id is None  # No single resolved entity

    def test_create_error_result(self):
        from resolvekit.core.model.result import (
            ReasonCode,
            ResolutionResult,
            ResolutionStatus,
        )

        result = ResolutionResult(
            status=ResolutionStatus.ERROR,
            reasons=[ReasonCode.STORE_ERROR],
        )
        assert result.status == ResolutionStatus.ERROR

    def test_result_explicit_status_required(self):
        with pytest.raises(ValidationError):
            ResolutionResult(status=None)  # type: ignore

    def test_query_text_field_defaults_none(self):
        result = ResolutionResult(status=ResolutionStatus.NO_MATCH)
        assert result.query_text is None

    def test_query_text_stored(self):
        result = ResolutionResult(
            status=ResolutionStatus.AMBIGUOUS,
            query_text="Paris",
        )
        assert result.query_text == "Paris"

    def test_repr_ambiguous_with_query_text(self):
        result = ResolutionResult(
            status=ResolutionStatus.AMBIGUOUS,
            query_text="Paris",
            candidates=[
                CandidateSummary(
                    entity_id="city/Paris_FR",
                    score=0.75,
                    entity_type="geo.city",
                    canonical_name="Paris, France",
                ),
                CandidateSummary(
                    entity_id="city/Paris_TX",
                    score=0.72,
                    entity_type="geo.city",
                    canonical_name="Paris, Texas",
                ),
            ],
        )
        r = repr(result)
        assert "AMBIGUOUS" in r
        assert "Paris, France: city/Paris_FR" in r
        assert "Paris, Texas: city/Paris_TX" in r

    def test_repr_ambiguous_without_query_text(self):
        result = ResolutionResult(
            status=ResolutionStatus.AMBIGUOUS,
            candidates=[
                CandidateSummary(entity_id="city/Paris_FR", score=0.75),
            ],
        )
        r = repr(result)
        assert "AMBIGUOUS" in r
        assert "city/Paris_FR" in r or "Paris" in r


class TestReasonCodeTimeout:
    def test_timeout_value(self):
        assert ReasonCode.TIMEOUT == "timeout"


class TestCandidateSummaryRepr:
    def test_repr_with_all_fields(self):
        cs = CandidateSummary(
            entity_id="country/USA",
            score=0.95,
            pack_id="geo",
            top_evidence=[
                CandidateEvidenceSummary(
                    source_name="exact_code", matched_field="code.iso2"
                )
            ],
        )
        r = repr(cs)
        assert r == "CandidateSummary('country/USA', score=0.95 [geo] (1 evidence))"

    def test_repr_no_score(self):
        cs = CandidateSummary(entity_id="country/USA")
        r = repr(cs)
        assert "score=?" in r

    def test_repr_no_pack(self):
        cs = CandidateSummary(entity_id="country/USA", score=0.80)
        r = repr(cs)
        assert "[" not in r

    def test_repr_no_evidence(self):
        cs = CandidateSummary(entity_id="country/USA", score=0.80)
        r = repr(cs)
        assert "evidence" not in r


class TestResolutionResultList:
    def test_empty_list(self):
        rrl = ResolutionResultList()
        assert len(rrl) == 0
        assert repr(rrl) == "ResolutionResultList(0 results, 0 resolved)"

    def test_repr_counts(self):
        rrl = ResolutionResultList(
            [
                ResolutionResult(
                    status=ResolutionStatus.RESOLVED,
                    entity_id="a",
                    score=0.9,
                    pack_id="geo",
                ),
                ResolutionResult(status=ResolutionStatus.NO_MATCH),
                ResolutionResult(status=ResolutionStatus.AMBIGUOUS),
            ]
        )
        assert repr(rrl) == "ResolutionResultList(3 results, 1 resolved)"

    def test_resolved_property(self):
        rrl = ResolutionResultList(
            [
                ResolutionResult(
                    status=ResolutionStatus.RESOLVED,
                    entity_id="a",
                    score=0.9,
                    pack_id="geo",
                ),
                ResolutionResult(status=ResolutionStatus.NO_MATCH),
            ]
        )
        resolved = rrl.resolved
        assert isinstance(resolved, ResolutionResultList)
        assert len(resolved) == 1
        assert resolved[0].entity_id == "a"

    def test_entity_ids_property(self):
        rrl = ResolutionResultList(
            [
                ResolutionResult(
                    status=ResolutionStatus.RESOLVED,
                    entity_id="country/USA",
                    score=0.9,
                    pack_id="geo",
                ),
                ResolutionResult(status=ResolutionStatus.NO_MATCH),
            ]
        )
        assert rrl.entity_ids == ["country/USA", None]

    def test_statuses_property(self):
        rrl = ResolutionResultList(
            [
                ResolutionResult(
                    status=ResolutionStatus.RESOLVED,
                    entity_id="a",
                    score=0.9,
                    pack_id="geo",
                ),
                ResolutionResult(status=ResolutionStatus.NO_MATCH),
            ]
        )
        assert rrl.statuses == [ResolutionStatus.RESOLVED, ResolutionStatus.NO_MATCH]

    def test_repr_html_returns_table(self):
        rrl = ResolutionResultList(
            [
                ResolutionResult(
                    status=ResolutionStatus.RESOLVED,
                    entity_id="country/USA",
                    score=0.9,
                    pack_id="geo",
                ),
            ]
        )
        html = rrl._repr_html_()
        assert "<table" in html
        assert "country/USA" in html
        assert "resolved" in html

    def test_list_operations(self):
        r1 = ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id="a",
            score=0.9,
            pack_id="geo",
        )
        r2 = ResolutionResult(status=ResolutionStatus.NO_MATCH)
        rrl = ResolutionResultList([r1])
        rrl.append(r2)
        assert len(rrl) == 2
