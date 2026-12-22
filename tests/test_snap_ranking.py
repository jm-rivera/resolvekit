"""Snap acceptance and the ranked search path it shares with diagnostics."""

from resolvekit import Resolver


def test_default_snap_rejects_one_shared_word():
    with Resolver.auto(warm=False) as resolver:
        for query, candidate in (
            ("republic", "country/CZE"),
            ("republic", "country/COD"),
            ("island", "country/NFK"),
            ("united", "country/TZA"),
        ):
            assert resolver.snap(query=query, candidates=[candidate]) is None
            assert (
                resolver.snap(query=query, candidates=[candidate], max_distance=1.0)
                == candidate
            )
        assert (
            resolver.snap(
                query="democratic republic congo",
                candidates=["country/CZE", "country/COD"],
            )
            == "country/COD"
        )


def test_default_snap_keeps_partial_names_that_lead_the_search():
    with Resolver.auto(warm=False) as resolver:
        for query, candidate in (
            ("papua", "country/PNG"),
            ("tobago", "country/TTO"),
        ):
            assert resolver.snap(query=query, candidates=[candidate]) == candidate


def test_default_snap_rejects_a_query_that_names_another_entity():
    with Resolver.auto(warm=False) as resolver:
        assert resolver.snap(query="south korea", candidates=["country/PRK"]) is None
        assert (
            resolver.snap(
                query="south korea", candidates=["country/PRK"], max_distance=0.6
            )
            == "country/PRK"
        )


def test_default_snap_accepts_a_candidates_own_name_shared_with_another_entity():
    with Resolver.auto(warm=False) as resolver:
        for query, candidate in (
            ("FIN", "org/oecd:agency:CZE:3"),
            ("MFA", "org/oecd:agency:ISL:1"),
        ):
            assert resolver.snap(query=query, candidates=[candidate]) == candidate


def test_snap_searches_without_restriction_only_for_inexact_hits(monkeypatch):
    with Resolver.auto(warm=False) as resolver:
        search = resolver._search_internal
        restricted = []

        def recorded(*args, **kwargs):
            restricted.append(kwargs.get("allowed_identities") is not None)
            return search(*args, **kwargs)

        monkeypatch.setattr(resolver, "_search_internal", recorded)
        assert resolver.snap(query="France", candidates=["country/FRA"])
        assert restricted == [True]
        restricted.clear()
        # A spelling correction reports the exact-name tier but is not exact.
        assert resolver.snap(query="Germny", candidates=["country/DEU"])
        assert restricted == [True, False]


def test_default_snap_accepts_similar_names_beyond_the_fts_budget():
    from resolvekit.capabilities import FullTextSearch

    rows = [{"id": f"a{i:02}", "name": f"Amber Trail {i:02}"} for i in range(75)]
    with Resolver.from_records(
        rows,
        name="name",
        id="id",
        capabilities=[FullTextSearch()],
        warm=False,
        cache=False,
    ) as resolver:
        hit = "custom/a74"
        assert resolver.snap(query="Amber Trail", candidates=[hit]) == hit
        for max_distance in (0.3, 0.5):
            assert (
                resolver.snap(
                    query="Amber", candidates=[hit], max_distance=max_distance
                )
                is None
            )
        assert resolver.snap(query="Amber", candidates=[hit], max_distance=0.6) == hit


def test_snap_skips_an_implausible_leader():
    from unittest.mock import MagicMock

    from resolvekit.core.api.search.snap import _snap_dispatch
    from resolvekit.core.model import CandidateSummary, MatchTier

    leader = CandidateSummary(entity_id="x/a", confidence=0.9, match_tier=MatchTier.FTS)
    second = CandidateSummary(entity_id="x/b", confidence=0.8, match_tier=MatchTier.FTS)
    resolver = MagicMock()
    resolver._search_internal.side_effect = (
        lambda *_, top_k, allowed_identities=None, **__: (
            [leader, second] if allowed_identities else [second]
        )[:top_k]
    )
    resolver._normalize.side_effect = lambda text, *_: MagicMock(normalized=text)
    resolver._runner.get_entity.return_value = MagicMock(
        canonical_name_norm="czech republic", names=[]
    )
    assert (
        _snap_dispatch(
            resolver=resolver,
            query="republic",
            candidates=["x/a", "x/b"],
            max_distance=0.5,
            domain=None,
            context=None,
        )
        == "x/b"
    )


def test_snap_empty_domain_means_no_filter():
    with Resolver.auto(warm=False) as resolver:
        for candidate in ("country/FRA", "France"):
            assert (
                resolver.snap(query="France", candidates=[candidate], domain=[])
                == "country/FRA"
            )


def _two_pack_runner(geo_store, org_store, runner_class=None):
    from resolvekit.core.engine.multi_runner import MultiPackRunner
    from resolvekit.core.engine.router import HybridRouter
    from resolvekit.packs.geo.pack import GeoPack
    from resolvekit.packs.org.pack import OrgPack

    return (runner_class or MultiPackRunner)(
        HybridRouter(["geo", "org"]),
        {"geo": GeoPack(), "org": OrgPack()},
        {"geo": geo_store, "org": org_store},
    )


def _springfields():
    from resolvekit.core.model import EntityRecord
    from tests.conftest import MockEntityStore

    return MockEntityStore(
        entities={
            entity_id: EntityRecord(
                entity_id=entity_id,
                entity_type="geo.city",
                canonical_name="Springfield",
                canonical_name_norm="springfield",
                attributes={"country_code": country},
            )
            for entity_id, country in (("x/1", "US"), ("x/2", "CA"))
        },
        names={"springfield": ["x/1", "x/2"]},
    )


def test_diagnostics_search_keeps_parent_country():
    from tests.conftest import MockEntityStore

    runner = _two_pack_runner(_springfields(), MockEntityStore())
    with Resolver(runner=runner, warm=False) as resolver:
        hits = resolver.diagnostics.search("Springfield")
        assert {hit.entity_id: hit.parent_country for hit in hits} == {
            "x/1": "US",
            "x/2": "CA",
        }


def _candidate(entity_id, tier, confidence):
    from resolvekit.core.model import (
        Candidate,
        CandidateEvidence,
        RetrievalSummary,
        ScoreSummary,
    )

    return Candidate(
        entity_id=entity_id,
        sources=[
            CandidateEvidence(entity_id=entity_id, source_name="test", match_tier=tier)
        ],
        retrieval=RetrievalSummary(best_source="test", best_raw_score=confidence),
        scores=ScoreSummary(raw_score=confidence, calibrated_score=confidence),
    )


def test_ranked_packs_merge_by_tier_then_normalized_confidence():
    from resolvekit.core.engine.interfaces import ConfidenceBand, PipelineResult
    from resolvekit.core.model import MatchTier, ResolutionResult, ResolutionStatus
    from tests.conftest import MockEntityStore

    runner = _two_pack_runner(MockEntityStore(), MockEntityStore())
    runner._confidence_bands = {
        "geo": ConfidenceBand(0.95, 0.9, 0.5),
        "org": ConfidenceBand(0.6, 0.4, 0.2),
    }

    def answer(pack, *candidates):
        runner._runners[pack].resolve_detailed = lambda *_, **__: PipelineResult(
            result=ResolutionResult(status=ResolutionStatus.NO_MATCH),
            candidates=list(candidates),
        )

    with Resolver(runner=runner, warm=False) as resolver:
        for geo_tier, org_tier in (
            (MatchTier.FTS, MatchTier.EXACT_NAME),
            (MatchTier.FTS, MatchTier.FTS),
        ):
            answer("geo", _candidate("x/geo", geo_tier, 0.87))
            answer("org", _candidate("x/org", org_tier, 0.86))
            hits = resolver.diagnostics.search("anything")
            assert [hit.entity_id for hit in hits] == ["x/org", "x/geo"]


def test_search_supports_runners_that_override_resolve_detailed():
    from resolvekit.core.engine.multi_runner import MultiPackRunner
    from resolvekit.core.engine.runner import PipelineRunner
    from tests.conftest import MockEntityStore

    class CustomMulti(MultiPackRunner):
        def resolve_detailed(self, query, context, *, trace_sink=None, deadline=None):
            return super().resolve_detailed(
                query, context, trace_sink=trace_sink, deadline=deadline
            )

    class CustomPipeline(PipelineRunner):
        def resolve_detailed(self, query, context, *, trace_sink=None, deadline=None):
            return super().resolve_detailed(
                query, context, trace_sink=trace_sink, deadline=deadline
            )

    nested = _two_pack_runner(_springfields(), MockEntityStore())
    nested._runners["geo"].__class__ = CustomPipeline
    single = _two_pack_runner(_springfields(), MockEntityStore())._runners["geo"]
    single.__class__ = CustomPipeline
    for runner in (
        _two_pack_runner(_springfields(), MockEntityStore(), CustomMulti),
        nested,
        single,
    ):
        with Resolver(runner=runner, warm=False) as resolver:
            hits = resolver.diagnostics.search("Springfield")
            assert {(hit.entity_id, hit.pack_id) for hit in hits} == {
                ("x/1", "geo"),
                ("x/2", "geo"),
            }
            assert resolver.snap(query="Springfield", candidates=["x/2"]) == "x/2"


def test_snap_loads_no_records_for_the_hits_it_ranks(monkeypatch):
    from resolvekit.core.api.search import ranked

    with Resolver.auto(warm=False) as resolver:

        def refuse(*_):
            raise AssertionError("snap loaded display records")

        monkeypatch.setattr(ranked, "_ranked_records", refuse)
        assert resolver.snap(query="Germny", candidates=["country/DEU"])
