"""Pack-attributed evidence through resolution, explanation, and search."""

from __future__ import annotations

import pickle
from dataclasses import fields

import pytest

from resolvekit import Resolver
from resolvekit._core.engine import MultiPackRunner
from resolvekit._core.engine.interfaces import PipelineResult
from resolvekit._core.model import (
    Candidate,
    EntityRecord,
    MatchTier,
    ReasonCode,
    ResolutionContext,
    ResolutionStatus,
)
from resolvekit._packs.geo import GeoPack
from resolvekit._packs.org import OrgPack
from tests.conftest import MockEntityStore


def _entity(entity_id: str, kind: str, name: str) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type=kind,
        canonical_name=name,
        canonical_name_norm=name.lower(),
    )


def _runner(
    order: tuple[str, ...], stores: dict[str, MockEntityStore]
) -> MultiPackRunner:
    return MultiPackRunner(
        packs={"geo": GeoPack(), "org": OrgPack()},
        stores=stores,
    )


def _paris_runner(
    order: tuple[str, ...], shared_id: bool, shared: str = "same/0"
) -> MultiPackRunner:
    stores = {}
    for pack, kind in (("geo", "geo.region"), ("org", "org.agreement")):
        entity_id = shared if shared_id else f"{pack}/0"
        stores[pack] = MockEntityStore(
            entities={entity_id: _entity(entity_id, kind, "Paris")},
            names={"paris": [entity_id]},
        )
    return _runner(order, stores)


def _details(
    resolver: Resolver,
    text: str,
    *,
    context: ResolutionContext | None = None,
    domain: str | None = None,
) -> PipelineResult:
    """Return the runner's result, which has the evidence of every candidate."""
    domains = None if domain is None else frozenset({domain})
    query, scope = resolver._prepare_query(text, context, domains)
    return resolver._runner.resolve_detailed(query, scope)


@pytest.mark.parametrize("order", [("geo", "org"), ("org", "geo")])
@pytest.mark.parametrize("shared_id", [False, True])
def test_ambiguous_evidence_follows_summary_order(order, shared_id):
    runner = _paris_runner(order, shared_id)
    context = ResolutionContext(entity_types={"geo.region", "org.agreement"})
    with Resolver(runner=runner, warm=False) as resolver:
        details = _details(resolver, "Paris", context=context)
        result = details.result
        summaries = result.candidates
        assert result.status == ResolutionStatus.AMBIGUOUS
        assert result.match_tier == MatchTier.EXACT_NAME
        assert result.reasons == (ReasonCode.AMBIGUOUS_DOMAIN_COLLISION,)
        assert [(s.pack_id, s.entity_type) for s in summaries] == [
            ("geo", "geo.region"),
            ("org", "org.agreement"),
        ]
        assert summaries[0].score == summaries[1].score
        assert details.candidates is not None
        geo, org = details.candidates
        assert org is not geo
        assert org.sources is not geo.sources
        for candidate, summary in zip(details.candidates, summaries, strict=True):
            assert candidate.entity_id == summary.entity_id
            assert candidate.scores.calibrated_score == summary.score
            assert candidate.sources[0].source_name == "exact_name"

        direct = resolver.resolve("Paris", context=context, to=None).explain()
        cached = resolver.resolve("Paris", context=context, to=None)
        assert resolver.info.cache.hits == 1
        assert cached.explain() == direct
        for rank, (alternative, summary) in enumerate(
            zip(direct.alternatives, summaries, strict=True), start=1
        ):
            assert alternative.rank == rank
            assert alternative.entity_id == summary.entity_id
            assert alternative.score == summary.score
            assert alternative.sources[0].name == "exact_name"
            assert alternative.sources[0].score == 0.95
        assert resolver.diagnostics.search("Paris", top_k=6, context=context) == list(
            summaries
        )


@pytest.mark.parametrize("order", [("geo", "org"), ("org", "geo")])
@pytest.mark.parametrize("shared_id", [False, True])
def test_exact_code_winner_gets_its_own_evidence(order, shared_id):
    geo_id = "same/0" if shared_id else "geo/0"
    org_id = "same/0" if shared_id else "org/0"
    runner = _runner(
        order,
        {
            "geo": MockEntityStore(
                entities={geo_id: _entity(geo_id, "geo.country", "United States")},
                codes={("iso2", "us"): [geo_id]},
            ),
            "org": MockEntityStore(
                entities={org_id: _entity(org_id, "org.agreement", "US Treaty")},
                names={"us": [org_id]},
            ),
        },
    )
    context = ResolutionContext(entity_types={"geo.country", "org.agreement"})
    with Resolver(runner=runner, warm=False) as resolver:
        details = _details(resolver, "US", context=context)
        assert details.result.status == ResolutionStatus.RESOLVED
        assert details.result.match_tier == MatchTier.EXACT_CODE
        assert details.result.reasons == (ReasonCode.EXACT_CODE_MATCH,)
        assert details.result.entity_id == geo_id
        assert details.result.pack_id == details.pack_id == "geo"
        assert details.candidates is not None
        (candidate,) = details.candidates
        assert candidate.sources[0].source_name == "exact_code"

        direct = resolver.resolve("US", context=context, to=None).explain()
        cached = resolver.resolve("US", context=context, to=None)
        assert resolver.info.cache.hits == 1
        assert cached.explain() == direct
        assert direct.primary_source == "exact_code"
        assert direct.pack_id == "geo"
        assert direct.winner is not None
        assert direct.winner.sources[0].name == "exact_code"


@pytest.mark.parametrize("drop_winner_details", [False, True])
def test_group_promotion_uses_final_pack_for_shared_id(
    monkeypatch, drop_winner_details
):
    runner = _paris_runner(("org", "geo"), shared_id=True, shared="groups/UN")
    resolve_detailed = runner.resolve_detailed

    def detailed(*args, **kwargs):
        pipeline = resolve_detailed(*args, **kwargs)
        assert pipeline.result.is_ambiguous
        assert pipeline.candidates
        # The detailed callback runs before the public group promotion.
        pipeline.pack_id = "org"
        if drop_winner_details:
            pipeline.candidates = [
                candidate
                for candidate in pipeline.candidates
                if candidate._origin_pack_id != "geo"
            ]
        return pipeline

    monkeypatch.setattr(runner, "resolve_detailed", detailed)
    with Resolver(runner=runner, warm=False) as resolver:
        result = resolver.resolve("Paris", to=None)
        scorecard = result.explain()
        assert result.pack_id == scorecard.pack_id == "geo"
        assert result.reasons == (ReasonCode.GROUP_PREFERENCE_TIEBREAK,)
        assert scorecard.primary_source == "exact_name"
        assert scorecard.winner is not None
        assert scorecard.winner.sources[0].name == "exact_name"
        assert scorecard.winner.sources[0].score == (
            None if drop_winner_details else 0.95
        )
        (alternative,) = scorecard.alternatives
        assert alternative.entity_id == scorecard.winner.entity_id
        assert alternative.sources[0].name == "exact_name"
        assert alternative.sources[0].score == 0.95


def test_candidate_runtime_attribution_preserves_model_contract():
    runner = _paris_runner(("geo", "org"), shared_id=True)
    with Resolver(runner=runner, warm=False) as resolver:
        pipeline = _details(resolver, "Paris")
        assert type(pipeline.candidates) is list
        assert pipeline.candidates is not None
        candidate = pipeline.candidates[0]
        assert candidate._origin_pack_id == "geo"

    neutral = candidate.model_copy()
    assert neutral._origin_pack_id is None
    assert neutral == candidate
    assert neutral.model_dump() == candidate.model_dump()
    keys = {
        "entity_id",
        "sources",
        "scores",
    }
    assert candidate.model_dump().keys() == keys
    assert Candidate.model_json_schema()["properties"].keys() == keys
    assert [field.name for field in fields(PipelineResult)] == [
        "result",
        "candidates",
        "pack_id",
    ]
    original_pickle = pickle.dumps(neutral)
    neutral._set_origin_pack_id("org")
    assert pickle.dumps(neutral) == original_pickle
    assert pickle.loads(pickle.dumps(candidate)) == candidate
    restored = pickle.loads(pickle.dumps(pipeline))
    assert restored.result.model_dump() == pipeline.result.model_dump()
    assert restored.candidates == pipeline.candidates
    assert restored.pack_id == pipeline.pack_id
