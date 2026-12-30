"""Tests for OrgDecisionPolicy."""

import pytest

from resolvekit._core.model import MatchTier


class TestOrgDecisionPolicy:
    def test_acronym_requires_higher_gap(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            Candidate,
            CandidateEvidence,
            MatchTier,
            NormalizedText,
            Query,
            ResolutionContext,
            ResolutionStatus,
            RetrievalSummary,
            ScoreSummary,
        )
        from resolvekit._packs.org.decision import OrgDecisionPolicy

        policy = OrgDecisionPolicy()
        query = Query(
            raw_text="IDA",
            normalized=NormalizedText(original="IDA", normalized="ida"),
        )

        # Two orgs with same acronym, close scores
        candidates = [
            Candidate(
                entity_id="org/IDA_WorldBank",
                sources=[
                    CandidateEvidence(
                        entity_id="org/IDA_WorldBank",
                        source_name="org_acronym",
                        raw_score=0.88,
                        match_tier=MatchTier.ACRONYM,
                    )
                ],
                retrieval=RetrievalSummary(best_source="org_acronym"),
                scores=ScoreSummary(raw_score=0.85, calibrated_score=0.85),
            ),
            Candidate(
                entity_id="org/IDA_Ireland",
                sources=[
                    CandidateEvidence(
                        entity_id="org/IDA_Ireland",
                        source_name="org_acronym",
                        raw_score=0.87,
                        match_tier=MatchTier.ACRONYM,
                    )
                ],
                retrieval=RetrievalSummary(best_source="org_acronym"),
                scores=ScoreSummary(raw_score=0.84, calibrated_score=0.84),
            ),
        ]

        result = policy.decide(query, ResolutionContext(), candidates, NullTraceSink())

        # Should be AMBIGUOUS due to acronym collision
        assert result.status == ResolutionStatus.AMBIGUOUS

    def test_resolves_with_parent_context(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            Candidate,
            CandidateEvidence,
            ConstraintOutcome,
            ConstraintRole,
            MatchTier,
            NormalizedText,
            Query,
            ResolutionContext,
            ResolutionStatus,
            RetrievalSummary,
            ScoreSummary,
            Severity,
        )
        from resolvekit._packs.org.decision import OrgDecisionPolicy

        policy = OrgDecisionPolicy()
        query = Query(
            raw_text="IDA",
            normalized=NormalizedText(original="IDA", normalized="ida"),
        )
        context = ResolutionContext(parent_ids=["org/WorldBankGroup"])

        # The gap, 0.88 - 0.80 = 0.08, is below the required 0.15. The parent
        # context tiebreak picks the candidate with the matching parent.
        candidates = [
            Candidate(
                entity_id="org/IDA_WorldBank",
                sources=[
                    CandidateEvidence(
                        entity_id="org/IDA_WorldBank",
                        source_name="org_acronym",
                        raw_score=0.88,
                        match_tier=MatchTier.ACRONYM,
                    )
                ],
                retrieval=RetrievalSummary(best_source="org_acronym"),
                scores=ScoreSummary(raw_score=0.88, calibrated_score=0.88),
                constraint_outcomes=[
                    ConstraintOutcome(
                        constraint_name="org_parent_constraint",
                        passed=True,
                        severity=Severity.SOFT,
                        role=ConstraintRole.PARENT_SCOPE,
                    )
                ],
            ),
            Candidate(
                entity_id="org/IDA_Ireland",
                sources=[
                    CandidateEvidence(
                        entity_id="org/IDA_Ireland",
                        source_name="org_acronym",
                        raw_score=0.80,
                        match_tier=MatchTier.ACRONYM,
                    )
                ],
                retrieval=RetrievalSummary(best_source="org_acronym"),
                scores=ScoreSummary(raw_score=0.80, calibrated_score=0.80),
                constraint_outcomes=[
                    ConstraintOutcome(
                        constraint_name="org_parent_constraint",
                        passed=False,
                        severity=Severity.SOFT,
                        role=ConstraintRole.PARENT_SCOPE,
                    )
                ],
            ),
        ]

        result = policy.decide(query, context, candidates, NullTraceSink())

        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "org/IDA_WorldBank"
        from resolvekit._core.model import ReasonCode

        assert ReasonCode.PARENT_CONTEXT_TIEBREAK in result.reasons

    def test_no_candidates_returns_no_match(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            NormalizedText,
            Query,
            ReasonCode,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit._packs.org.decision import OrgDecisionPolicy

        policy = OrgDecisionPolicy()
        query = Query(
            raw_text="Unknown Org",
            normalized=NormalizedText(original="Unknown Org", normalized="unknown org"),
        )

        result = policy.decide(query, ResolutionContext(), [], NullTraceSink())

        assert result.status == ResolutionStatus.NO_MATCH
        assert ReasonCode.NO_CANDIDATES in result.reasons

    def test_below_threshold_returns_no_match(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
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
        from resolvekit._packs.org.decision import OrgDecisionPolicy

        policy = OrgDecisionPolicy()
        query = Query(
            raw_text="Some Org",
            normalized=NormalizedText(original="Some Org", normalized="some org"),
        )

        candidates = [
            Candidate(
                entity_id="org/SomeOrg",
                sources=[
                    CandidateEvidence(
                        entity_id="org/SomeOrg",
                        source_name="org_fts",
                        raw_score=0.5,
                        match_tier=MatchTier.FTS,
                    )
                ],
                retrieval=RetrievalSummary(best_source="org_fts"),
                scores=ScoreSummary(
                    raw_score=0.5, calibrated_score=0.5
                ),  # Below threshold
            ),
        ]

        result = policy.decide(query, ResolutionContext(), candidates, NullTraceSink())

        assert result.status == ResolutionStatus.NO_MATCH
        assert ReasonCode.BELOW_THRESHOLD in result.reasons


class TestOrgDecisionGapBoundaries:
    """Exact gap boundaries for acronym and other queries.

    ``_is_acronym_like`` reads ``query.normalized.original``, so acronym queries
    set ``original="IDA"`` to require the 0.15 gap. ``context.parent_ids`` stays
    None, so the parent tiebreak cannot hide the gap. The evidence tier sets the
    reason code.
    """

    def _make_cand(
        self,
        entity_id: str,
        score: float,
        tier: MatchTier,
    ):  # type: ignore[return]
        from resolvekit._core.model import (
            Candidate,
            CandidateEvidence,
            RetrievalSummary,
            ScoreSummary,
        )

        return Candidate(
            entity_id=entity_id,
            sources=[
                CandidateEvidence(
                    entity_id=entity_id,
                    source_name=tier.value,
                    raw_score=score,
                    match_tier=tier,
                )
            ],
            retrieval=RetrievalSummary(best_source=tier.value),
            scores=ScoreSummary(raw_score=score, calibrated_score=score),
        )

    def _acronym_query(self):  # type: ignore[return]
        from resolvekit._core.model import NormalizedText, Query

        return Query(
            raw_text="IDA",
            normalized=NormalizedText(original="IDA", normalized="ida"),
        )

    def _non_acronym_query(self):  # type: ignore[return]
        from resolvekit._core.model import NormalizedText, Query

        return Query(
            raw_text="World Bank",
            normalized=NormalizedText(original="World Bank", normalized="world bank"),
        )

    def test_acronym_gap_below_acronym_min_is_ambiguous(self) -> None:
        """A gap of 0.14, below ACRONYM_MIN_GAP=0.15, is AMBIGUOUS.

        The reason ACRONYM_MATCH_AMBIGUOUS shows that the acronym branch ran.
        """
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            ReasonCode,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit._packs.org.decision import OrgDecisionPolicy

        policy = OrgDecisionPolicy()
        # top=0.85, second=0.71, gap=0.14 < 0.15
        candidates = [
            self._make_cand("org/A", 0.85, MatchTier.ACRONYM),
            self._make_cand("org/B", 0.71, MatchTier.ACRONYM),
        ]
        result = policy.decide(
            self._acronym_query(),
            ResolutionContext(parent_ids=None),
            candidates,
            NullTraceSink(),
        )

        assert result.status == ResolutionStatus.AMBIGUOUS
        assert ReasonCode.ACRONYM_MATCH_AMBIGUOUS in result.reasons

    def test_acronym_gap_at_acronym_min_resolves(self) -> None:
        """A gap equal to ACRONYM_MIN_GAP=0.15 resolves.

        The check is ``gap < required_gap``.
        """
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            ReasonCode,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit._packs.org.decision import OrgDecisionPolicy

        policy = OrgDecisionPolicy()
        candidates = [
            self._make_cand("org/A", 0.85, MatchTier.ACRONYM),
            self._make_cand("org/B", 0.70, MatchTier.ACRONYM),
        ]
        result = policy.decide(
            self._acronym_query(),
            ResolutionContext(parent_ids=None),
            candidates,
            NullTraceSink(),
        )

        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "org/A"
        assert ReasonCode.ACRONYM_MATCH in result.reasons

    def test_non_acronym_gap_at_default_min_resolves(self) -> None:
        """A gap of at least DEFAULT_MIN_GAP=0.10 resolves.

        0.80 - 0.70 is 0.10000000000000009 in floats. 0.85 - 0.75 is just under
        0.10 and would be AMBIGUOUS.
        """
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            ReasonCode,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit._packs.org.decision import OrgDecisionPolicy

        policy = OrgDecisionPolicy()
        candidates = [
            self._make_cand("org/A", 0.80, MatchTier.FTS),
            self._make_cand("org/B", 0.70, MatchTier.FTS),
        ]
        result = policy.decide(
            self._non_acronym_query(),
            ResolutionContext(parent_ids=None),
            candidates,
            NullTraceSink(),
        )

        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "org/A"
        assert ReasonCode.FTS_MATCH in result.reasons

    def test_non_acronym_gap_below_default_min_is_ambiguous(self) -> None:
        """A gap below DEFAULT_MIN_GAP=0.10 is AMBIGUOUS.

        0.85 - 0.76 is 0.08999... in floats.
        """
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            ReasonCode,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit._packs.org.decision import OrgDecisionPolicy

        policy = OrgDecisionPolicy()
        candidates = [
            self._make_cand("org/A", 0.85, MatchTier.FTS),
            self._make_cand("org/B", 0.76, MatchTier.FTS),
        ]
        result = policy.decide(
            self._non_acronym_query(),
            ResolutionContext(parent_ids=None),
            candidates,
            NullTraceSink(),
        )

        assert result.status == ResolutionStatus.AMBIGUOUS
        assert ReasonCode.AMBIGUOUS_LOW_GAP in result.reasons

    @pytest.mark.parametrize(
        ("exact_id", "rival_tier", "country", "expected"),
        [
            # The rival came only from search, so the sole exact match wins.
            ("org/A", MatchTier.FUZZY, None, "org/A"),
            ("org/A", MatchTier.FTS, None, "org/A"),
            ("org/oecd:agency:1014:6", MatchTier.FTS, None, "org/oecd:agency:1014:6"),
            # The rival also matched exactly or by acronym, so the tie stands.
            ("org/A", MatchTier.EXACT_NAME, None, None),
            ("org/A", MatchTier.ACRONYM, None, None),
            # A national agency's name ("Government") needs its donor in context.
            ("org/oecd:agency:FRA:1", MatchTier.FTS, None, None),
            ("org/oecd:agency:FRA:1", MatchTier.FTS, "FR", "org/oecd:agency:FRA:1"),
        ],
    )
    def test_sole_exact_match_breaks_acronym_tie(
        self,
        exact_id: str,
        rival_tier: MatchTier,
        country: str | None,
        expected: str | None,
    ) -> None:
        """Gap 0.07 sits below ACRONYM_MIN_GAP, as for "IsDB" on the bundled data."""
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import ResolutionContext
        from resolvekit._packs.org.decision import OrgDecisionPolicy

        candidates = [
            self._make_cand(exact_id, 0.92, MatchTier.EXACT_NAME),
            self._make_cand("org/B", 0.85, rival_tier),
        ]
        result = OrgDecisionPolicy().decide(
            self._acronym_query(),
            ResolutionContext(country=country),
            candidates,
            NullTraceSink(),
        )

        assert result.entity_id == expected
