"""Characterization tests for GeoDecisionPolicy reason-code derivation."""

from __future__ import annotations


def _fuzzy_candidate(entity_id: str = "geo/X", score: float = 0.85):
    from resolvekit.core.model import (
        Candidate,
        CandidateEvidence,
        MatchTier,
        RetrievalSummary,
        ScoreSummary,
    )

    return Candidate(
        entity_id=entity_id,
        sources=[
            CandidateEvidence(
                entity_id=entity_id,
                source_name="geo_fuzzy_retrieval",
                raw_score=score,
                match_tier=MatchTier.FUZZY,
            )
        ],
        retrieval=RetrievalSummary(best_source="geo_fuzzy_retrieval"),
        scores=ScoreSummary(raw_score=score, calibrated_score=score),
    )


class TestGeoResolvedReason:
    """Pin reason-code derivation for the FUZZY tier on current HEAD."""

    def test_fuzzy_tier_win_returns_fuzzy_match(self) -> None:
        """FUZZY evidence resolves to FUZZY_MATCH via the base tier-map."""
        from resolvekit.core.explain import NullTraceSink
        from resolvekit.core.model import (
            NormalizedText,
            Query,
            ReasonCode,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit.packs.geo.decision import GeoDecisionPolicy

        policy = GeoDecisionPolicy()
        query = Query(
            raw_text="springfeld",
            normalized=NormalizedText(original="springfeld", normalized="springfeld"),
        )
        result = policy.decide(
            query, ResolutionContext(), [_fuzzy_candidate()], NullTraceSink()
        )

        assert result.status == ResolutionStatus.RESOLVED
        assert result.reasons == (ReasonCode.FUZZY_MATCH,)

    def test_geo_fuzzy_reranker_source_returns_fuzzy_match(self) -> None:
        """Both geo fuzzy sources (geo_fuzzy and geo_fuzzy_retrieval) report FUZZY_MATCH."""
        from resolvekit.core.explain import NullTraceSink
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

        score = 0.85
        entity_id = "geo/X"
        candidate = Candidate(
            entity_id=entity_id,
            sources=[
                CandidateEvidence(
                    entity_id=entity_id,
                    source_name="geo_fuzzy",
                    raw_score=score,
                    match_tier=MatchTier.FUZZY,
                )
            ],
            retrieval=RetrievalSummary(best_source="geo_fuzzy"),
            scores=ScoreSummary(raw_score=score, calibrated_score=score),
        )
        policy = GeoDecisionPolicy()
        query = Query(
            raw_text="springfeld",
            normalized=NormalizedText(original="springfeld", normalized="springfeld"),
        )
        result = policy.decide(query, ResolutionContext(), [candidate], NullTraceSink())

        assert result.status == ResolutionStatus.RESOLVED
        assert result.reasons == (ReasonCode.FUZZY_MATCH,)

    def test_fuzzy_tier_win_is_resolved(self) -> None:
        """Sanity: FUZZY-tier single candidate reaches RESOLVED with the expected entity_id."""
        from resolvekit.core.explain import NullTraceSink
        from resolvekit.core.model import (
            NormalizedText,
            Query,
            ResolutionContext,
            ResolutionStatus,
        )
        from resolvekit.packs.geo.decision import GeoDecisionPolicy

        policy = GeoDecisionPolicy()
        query = Query(
            raw_text="springfeld",
            normalized=NormalizedText(original="springfeld", normalized="springfeld"),
        )
        candidate = _fuzzy_candidate(entity_id="geo/Springfield_IL")
        result = policy.decide(query, ResolutionContext(), [candidate], NullTraceSink())

        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "geo/Springfield_IL"


def test_unrated_local_alias_cannot_displace_canonical_name():
    from resolvekit.core.explain import NullTraceSink
    from resolvekit.core.model import (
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
    from resolvekit.packs.geo.decision import GeoDecisionPolicy
    from resolvekit.packs.geo.features import GeoFeaturesV1

    def candidate(key, field, score, prominence):
        return Candidate(
            entity_id=key,
            sources=[
                CandidateEvidence(
                    entity_id=key,
                    source_name="geo_exact_name",
                    raw_score=1,
                    matched_field=field,
                    match_tier=MatchTier.EXACT_NAME,
                )
            ],
            retrieval=RetrievalSummary(best_source="geo_exact_name"),
            features=GeoFeaturesV1(
                exact_name_hit=True,
                hierarchy_rank=0.35,
                candidate_prominence=prominence,
            ),
            scores=ScoreSummary(raw_score=score, calibrated_score=score),
        )

    query = Query(
        raw_text="Town", normalized=NormalizedText(original="Town", normalized="town")
    )
    policy = GeoDecisionPolicy()
    canonical = candidate("geo/1", "name.canonical", 0.82, 0.0)
    alias = candidate("geo/2", "name.alias", 0.92, None)
    result = policy.decide(
        query, ResolutionContext(), [canonical, alias], NullTraceSink()
    )
    assert result.status == ResolutionStatus.AMBIGUOUS
    assert {c.entity_id for c in result.candidates} == {"geo/1", "geo/2"}
    assert (
        policy.decide(query, ResolutionContext(), [alias], NullTraceSink()).entity_id
        == "geo/2"
    )
    rated = candidate("geo/2", "name.alias", 0.92, 1.0)
    assert (
        policy.decide(
            query, ResolutionContext(), [canonical, rated], NullTraceSink()
        ).entity_id
        == "geo/2"
    )
    old_code = CandidateEvidence(
        entity_id=alias.entity_id, source_name="custom_exact_code", raw_score=1
    )
    coded = alias.model_copy(update={"sources": [*alias.sources, old_code]})
    assert (
        policy.decide(
            query, ResolutionContext(), [canonical, coded], NullTraceSink()
        ).entity_id
        == alias.entity_id
    )
    same = candidate("geo/3", "name.canonical", 0.92, 1.0)
    scoped = ResolutionContext(parent_ids=["geo/P"], entity_types=["geo.admin4"])
    assert policy.decide(query, scoped, [canonical, same], NullTraceSink()).is_ambiguous

    def village(c):
        return c.model_copy(
            update={"features": c.features.model_copy(update={"hierarchy_rank": 0.25})}
        )

    places = [village(canonical), village(same)]
    nearby = village(candidate("geo/4", "name.fuzzy", 0.99, 1.0))
    nearby.sources[0] = nearby.sources[0].model_copy(
        update={"match_tier": MatchTier.FUZZY}
    )
    for choices in [places, [nearby, *places]]:
        result = policy.decide(query, ResolutionContext(), choices, NullTraceSink())
        assert result.is_ambiguous
        assert {c.entity_id for c in result.candidates[:2]} == {"geo/1", "geo/3"}

    weak = [
        village(candidate(key, "name.canonical", 0.24, None))
        for key in ["geo/1", "geo/3"]
    ]
    result = policy.decide(query, ResolutionContext(), weak, NullTraceSink())
    assert result.status == ResolutionStatus.NO_MATCH
