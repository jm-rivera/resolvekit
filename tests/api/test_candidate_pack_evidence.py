"""Pack-attributed evidence through resolution, explanation, and search."""

from __future__ import annotations

import pickle
from dataclasses import fields

import pytest
from pydantic.json_schema import GenerateJsonSchema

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
    order: tuple[str, ...], shared_id: bool, geo_type: str = "geo.city"
) -> MultiPackRunner:
    stores = {}
    for pack, kind in (("geo", geo_type), ("org", "org.agreement")):
        entity_id = "same/0" if shared_id else f"{pack}/0"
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
    context = ResolutionContext(entity_types={"geo.city", "org.agreement"})
    with Resolver(runner=runner, warm=False) as resolver:
        details = _details(resolver, "Paris", context=context)
        result = details.result
        summaries = result.candidates
        assert result.status == ResolutionStatus.AMBIGUOUS
        assert result.match_tier == MatchTier.EXACT_NAME
        assert result.reasons == (ReasonCode.AMBIGUOUS_DOMAIN_COLLISION,)
        assert [(s.pack_id, s.entity_type) for s in summaries] == [
            ("org", "org.agreement"),
            ("geo", "geo.city"),
        ]
        assert summaries[0].score > summaries[1].score
        assert details.candidates is not None
        org, geo = details.candidates
        assert org is not geo
        assert org.sources is not geo.sources
        assert org.constraint_outcomes is not geo.constraint_outcomes
        for candidate, summary in zip(details.candidates, summaries, strict=True):
            assert candidate.entity_id == summary.entity_id
            assert candidate.scores.calibrated_score == summary.score
            assert candidate.sources[0].source_name == f"{summary.pack_id}_exact_name"
            assert [o.constraint_name for o in candidate.constraint_outcomes] == [
                f"{summary.pack_id}_type_constraint",
            ]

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
            assert alternative.sources[0].name == f"{summary.pack_id}_exact_name"
            assert alternative.sources[0].score == 1.0
            assert [o.name for o in alternative.constraints] == [
                f"{summary.pack_id}_type_constraint",
            ]
        assert direct.alternatives[0].key_features["token_set_sim"] == 1.0
        assert direct.alternatives[1].key_features["fuzzy_token_sim"] == 1.0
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
        assert candidate.sources[0].source_name == "geo_exact_code"
        assert candidate.constraint_outcomes[0].constraint_name == "geo_type_constraint"

        direct = resolver.resolve("US", context=context, to=None).explain()
        cached = resolver.resolve("US", context=context, to=None)
        assert resolver.info.cache.hits == 1
        assert cached.explain() == direct
        assert direct.primary_source == "geo_exact_code"
        assert direct.pack_id == "geo"
        assert direct.winner is not None
        assert direct.winner.sources[0].name == "geo_exact_code"
        assert direct.winner.key_features["exact_code_hit"] is True
        assert direct.winner.constraints[0].name == "geo_type_constraint"


@pytest.mark.parametrize("drop_winner_details", [False, True])
def test_group_promotion_uses_final_pack_for_shared_id(
    monkeypatch, drop_winner_details
):
    runner = _paris_runner(("org", "geo"), shared_id=True, geo_type="geo.organization")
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
        assert scorecard.primary_source == "geo_exact_name"
        assert scorecard.winner is not None
        assert scorecard.winner.sources[0].name == "geo_exact_name"
        assert scorecard.winner.sources[0].score == (
            None if drop_winner_details else 1.0
        )
        (alternative,) = scorecard.alternatives
        assert alternative.entity_id == scorecard.winner.entity_id
        assert alternative.sources[0].name == "org_exact_name"
        assert alternative.sources[0].score == 1.0


class _CandidateJsonSchema(GenerateJsonSchema):
    def is_instance_schema(self, schema):
        # The existing FeatureVector protocol is opaque to JSON schema generation.
        return {}


def test_candidate_runtime_attribution_preserves_model_contract():
    runner = _paris_runner(("geo", "org"), shared_id=True)
    with Resolver(runner=runner, warm=False) as resolver:
        pipeline = _details(resolver, "Paris")
        assert type(pipeline.candidates) is list
        assert pipeline.candidates is not None
        candidate = pipeline.candidates[0]
        assert candidate._origin_pack_id == "org"

    neutral = candidate.model_copy()
    assert neutral._origin_pack_id is None
    assert neutral == candidate
    assert neutral.model_dump() == candidate.model_dump()
    keys = {
        "entity_id",
        "sources",
        "retrieval",
        "features",
        "scores",
        "constraint_outcomes",
    }
    assert candidate.model_dump().keys() == keys
    assert (
        Candidate.model_json_schema(schema_generator=_CandidateJsonSchema)[
            "properties"
        ].keys()
        == keys
    )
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


class _TreatyStore(MockEntityStore):
    def search_fulltext(self, query_norm, fields=None, limit=10):
        return [(f"same/{i}", 1.0 / i, i) for i in range(1, 6)][:limit]


def _treaties():
    return {
        f"same/{i}": _entity(
            f"same/{i}", "org.agreement", f"Treaty {i}" if i else "Paris"
        )
        for i in range(6)
    }


def test_search_ignores_policy_replacement_of_visible_summary(monkeypatch):
    runner = _runner(
        ("geo", "org"),
        {
            "geo": MockEntityStore(),
            "org": _TreatyStore(entities=_treaties(), names={"paris": ["same/0"]}),
        },
    )
    detailed = runner.resolve_detailed

    def replace_fifth(*args, **kwargs):
        pipeline = detailed(*args, **kwargs)
        if kwargs.get("_ranked"):
            return pipeline
        summaries = pipeline.result.candidates
        other = summaries[-1].model_copy(update={"entity_id": "same/9"})
        pipeline.result = pipeline.result.model_copy(
            update={"candidates": (*summaries[:-1], other)}
        )
        return pipeline

    monkeypatch.setattr(runner, "resolve_detailed", replace_fifth)
    with Resolver(runner=runner, warm=False) as resolver:
        details = _details(resolver, "Paris", domain="org")
        assert details.result.candidates[-1].entity_id == "same/9"
        hits = resolver.diagnostics.search("Paris", domain="org", top_k=6)
        assert [hit.entity_id for hit in hits] == [f"same/{i}" for i in range(6)]


@pytest.mark.parametrize("order", [("geo", "org"), ("org", "geo")])
@pytest.mark.parametrize("missing", [None, "record", "store"])
def test_search_overflow_hydrates_from_producing_pack(monkeypatch, order, missing):
    treaties = _treaties()
    runner = _runner(
        order,
        {
            "geo": MockEntityStore(
                entities={"same/5": _entity("same/5", "geo.city", "Wrong Geo")}
            ),
            "org": _TreatyStore(entities=treaties, names={"paris": ["same/0"]}),
        },
    )

    def store_for_domain(pack_id):
        assert pack_id == "org"
        return MockEntityStore()

    with (
        Resolver(runner=runner, warm=False) as resolver,
        monkeypatch.context() as patch,
    ):
        if missing == "store":
            patch.setitem(runner._stores, "org_peer", runner._stores["geo"])
            patch.delitem(runner._stores, "org")
        elif missing == "record":
            patch.setattr(runner, "store_for_domain", store_for_domain)
        results = resolver.diagnostics.search("Paris", domain="org", top_k=6)
        assert [summary.entity_id for summary in results] == [
            f"same/{i}" for i in range(6)
        ]
        for top_k in (4, 5):
            assert (
                resolver.diagnostics.search("Paris", domain="org", top_k=top_k)
                == results[:top_k]
            )

    last = results[-1]
    assert last.pack_id == "org"
    assert last.top_evidence[0].source_name == "org_fts"
    assert last.canonical_name == ("Treaty 5" if missing is None else None)
    assert last.entity_type == ("org.agreement" if missing is None else None)


def test_single_routed_ambiguity_follows_summary_order_with_missing_details(
    monkeypatch,
):
    treaties = {
        f"same/{i}": _entity(
            f"same/{i}", "org.agreement", f"Treaty {i}" if i else "Paris"
        )
        for i in range(6)
    }
    runner = _runner(
        ("geo", "org"),
        {
            "geo": MockEntityStore(),
            "org": _TreatyStore(entities=treaties, names={"paris": ["same/0"]}),
        },
    )
    org_runner = runner._runners["org"]
    resolve_detailed = org_runner.resolve_detailed

    def detailed(*args, **kwargs):
        pipeline = resolve_detailed(*args, **kwargs)
        if kwargs.get("_ranked"):
            return pipeline
        assert pipeline.candidates
        a, b, c, *_ = pipeline.result.candidates
        result = pipeline.result.model_copy(
            update={
                "status": ResolutionStatus.AMBIGUOUS,
                "entity_id": None,
                "candidates": (c, b, a),
            }
        )
        return PipelineResult(
            result=result,
            candidates=[
                full for full in pipeline.candidates if full.entity_id != b.entity_id
            ],
        )

    monkeypatch.setattr(org_runner, "resolve_detailed", detailed)
    with Resolver(runner=runner, warm=False) as resolver:
        details = _details(resolver, "Paris", domain="org")
        assert details.pack_id == "org"
        assert details.result.is_ambiguous
        assert [summary.entity_id for summary in details.result.candidates] == [
            "same/2",
            "same/1",
            "same/0",
        ]
        assert details.candidates is not None
        assert [candidate.entity_id for candidate in details.candidates] == [
            "same/2",
            "same/0",
        ]
        hits = resolver.diagnostics.search("Paris", domain="org", top_k=6)
        assert [hit.entity_id for hit in hits] == [f"same/{i}" for i in range(6)]


def test_interleaving_recovers_the_pack_of_an_unqualified_summary(monkeypatch):
    runner = _paris_runner(("geo", "org"), shared_id=True)
    geo_runner = runner._runners["geo"]
    resolve_detailed = geo_runner.resolve_detailed

    def detailed(*args, **kwargs):
        pipeline = resolve_detailed(*args, **kwargs)
        (summary,) = pipeline.result.candidates
        pipeline.result = pipeline.result.model_copy(
            update={"candidates": (summary.model_copy(update={"pack_id": None}),)}
        )
        return pipeline

    monkeypatch.setattr(geo_runner, "resolve_detailed", detailed)
    with Resolver(runner=runner, warm=False) as resolver:
        details = _details(resolver, "Paris")
        assert [summary.pack_id for summary in details.result.candidates] == [
            "org",
            "geo",
        ]
        assert details.candidates is not None
        assert [c.sources[0].source_name for c in details.candidates] == [
            "org_exact_name",
            "geo_exact_name",
        ]
