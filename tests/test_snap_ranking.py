"""Snap acceptance and the ranked search path it shares with diagnostics."""

from decimal import Decimal

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import PreferTypes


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


def test_snap_skips_missing_values_and_reads_numbers():
    with Resolver.auto(warm=False) as resolver:
        candidates = [None, Decimal("sNaN"), 404, "France"]
        for query, found in (
            ("France", "France"),
            ("Kenya", 404),
            (404, 404),
            (None, None),
        ):
            assert resolver.snap(query=query, candidates=candidates) == found
        with pytest.raises(TypeError):
            resolver.snap(query="France", candidates=["France", object()])
        unknown = {"entity_types": ["geo.countri"]}
        with pytest.warns(UserWarning, match=r"geo\.countri"):
            resolver.snap(query=404, candidates=["Kenya"], context=unknown)


def test_snap_returns_the_candidate_that_the_query_equals():
    congo = ["DR Congo", "Congo"]
    with Resolver.auto(warm=False) as resolver:
        for query, candidates, options, expected in (
            ("Congo", congo, {}, "Congo"),
            ("Other", ["Germany", "Other"], {}, "Other"),
            (" don\u2019t  KNOW", ["France", "Don't know"], {}, "Don't know"),
            # An identical one comes before one in other capitals.
            ("France", ["FRANCE", "France"], {}, "France"),
            ("france", ["FRANCE", "France"], {}, "FRANCE"),
            ("US", ["us", "US"], {"to": "iso3"}, "USA"),
            ("NA", ["ZA", "NA"], {}, "NA"),
            # Filters leave out what a label names, and "Other" names nothing.
            ("France", ["France"], {"context": {"country": "DE"}}, None),
            ("France", ["France"], {"domain": "org"}, None),
            ("Other", ["Other"], {"context": {"country": "DE"}}, "Other"),
            # Organization records are called "Other".
            ("Other", ["Germany", "Other"], {"domain": "geo"}, "Other"),
            ("NA", ["NA"], {"domain": "org"}, None),
            # Agencies hold the word "General" in a longer name.
            ("General", ["Germany", "General"], {"domain": "geo"}, "General"),
            ("country/FRA", ["country/FRA"], {"domain": "org"}, None),
            ("country/FRA", ["country/FRA"], {"context": {"country": "DE"}}, None),
            ("country/ZZZ", ["country/ZZZ"], {"domain": "geo"}, "country/ZZZ"),
            ("Congo", congo, {"context": {"country": "CG"}}, "Congo"),
            # An output needs one entity.
            ("France", ["France"], {"to": "iso3"}, "FRA"),
            ("Congo", congo, {"to": "iso3"}, None),
            ("Congo", congo, {"to": "iso3", "context": {"country": "CG"}}, "COG"),
            ("Other", ["Germany", "Other"], {"to": "iso3"}, None),
        ):
            found = resolver.snap(query=query, candidates=candidates, **options)
            assert found == expected, (query, options)


def test_snap_gives_no_other_candidate_for_text_that_an_ambiguous_one_can_mean():
    candidates = ["Congo", "DR Congo"]
    with Resolver.auto(warm=False) as resolver:
        for query in ("Kongo", "The Congo", "Congo-Brazzaville"):
            assert resolver.snap(query=query, candidates=candidates) is None
        assert resolver.snap(query="Zaire", candidates=candidates) == "DR Congo"
    # More posts have the name than a result lists as candidates.
    posts = [
        {"id": f"p{i}", "name": f"Post {i}x", "alias": ["Health Post", f"HP{i}"]}
        for i in range(12)
    ]
    posts.append({"id": "annex", "name": "Harbour Annex", "alias": ["HP11"]})
    with Resolver.from_records(
        posts, id="id", name="name", aliases="alias", cache=False
    ) as own:
        listed = ["Health Post", "Harbour Annex"]
        assert own.snap(query="HP11", candidates=listed) is None
        assert own.snap(query="custom/p1", candidates=["custom/p1"], to="name") == (
            "Post 1x"
        )


def test_snap_reads_a_candidate_na_as_a_code():
    with Resolver.auto(warm=False) as resolver:
        for candidates, expected in (
            (["NA", "ZA"], "NA"),
            ([None, float("nan"), "ZA"], None),
            (["na", "ZA"], None),
        ):
            assert resolver.snap(query="Namibia", candidates=candidates) == expected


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


def test_snap_decides_among_candidates_that_share_a_name_as_resolve_does():
    with Resolver.auto(warm=False) as resolver:
        for query, candidates, expected in (
            ("Congo", ["Congo-Brazzaville", "Congo-Kinshasa"], None),
            ("Congo", ["country/COD", "country/FRA"], "country/COD"),
            (
                "Federal Ministry of Finance",
                ["org/oecd:agency:AUT:1", "org/oecd:agency:DEU:5"],
                None,
            ),
            ("BMF", ["org/oecd:agency:AUT:1", "org/oecd:agency:DEU:5"], None),
            ("Cyprus", ["org/oecd:agency:CYP:1", "country/CYP"], "country/CYP"),
            ("Vrgin Islands", ["country/VGB", "country/VIR"], None),
            ("Vrgin Islands", ["country/VIR", "country/FRA"], "country/VIR"),
            ("Cngo", ["country/COD", "country/COG"], None),
            ("Mata", ["country/MLT", "org/oecd:agency:MLT:1"], "country/MLT"),
            (
                "Ezport-Import bank",
                ["African_Export_Import_Bank", "org/oecd:agency:USA:31"],
                None,
            ),
            ("Cigna", ["Cigna Corporation", "Apple Inc."], "Cigna Corporation"),
            ("Formasa", ["org/oecd:agency:SWE:81"], "org/oecd:agency:SWE:81"),
        ):
            assert resolver.snap(query=query, candidates=candidates) == expected


def test_snap_applies_the_type_preference_to_candidates_that_share_a_name():
    candidates = ["country/PSE", "org/oecd:provider:551"]
    for preferred, expected in (
        ("org.institution", "org/oecd:provider:551"),
        ("geo.country", "country/PSE"),
    ):
        with Resolver.auto(
            warm=False, capabilities=[PreferTypes(preferred)]
        ) as resolver:
            query = "Palestinian Authority"
            assert resolver.snap(query=query, candidates=candidates) == expected
            # The country scores just under 0.92, and the organization has 0.92.
            strict = resolver.snap(
                query=query, candidates=candidates, max_distance=0.08
            )
            assert strict == (None if expected == "country/PSE" else expected)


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
        # A spelling correction is not exact.
        assert resolver.snap(query="Germny", candidates=["country/DEU"])
        assert restricted == [True, False]


def test_default_snap_rejects_text_that_resembles_no_name():
    countries = ["Cook Islands", "Singapore", "Dominican Republic", "Montserrat"]
    with Resolver.auto(warm=False) as resolver:
        for query in ("Insulin", "RSG", "doing", "JMS"):
            assert resolver.snap(query=query, candidates=countries) is None
        for query, candidate in (
            ("Central African Rep.", "country/CAF"),
            ("Cayman Is.", "country/CYM"),
        ):
            assert resolver.snap(query=query, candidates=[candidate]) == candidate


def test_snap_reads_the_same_forms_of_a_name_as_resolve():
    with Resolver.auto(warm=False) as resolver:
        for query, candidates, expected in (
            ("N Korea", ["South Korea", "North Korea"], "North Korea"),
            ("S. Africa", ["Southern Africa", "South Africa"], "South Africa"),
            # It names South Africa, which is no candidate.
            ("S. Africa", ["Southern Africa"], None),
            ("S. Kitts", ["Saint Kitts and Nevis"], "Saint Kitts and Nevis"),
            ("World Bank Group (WBG)", ["World Bank Group"], "World Bank Group"),
            # Two islands have the name.
            ("S. Martin", ["country/MAF"], "country/MAF"),
            ("S. Martin", ["country/MAF", "country/SXM"], None),
            # The word rule is for the caller's own records.
            ("Rep of Chile", ["country/CHL"], "country/CHL"),
            ("t Lucia", ["country/LCA"], "country/LCA"),
        ):
            assert resolver.snap(query=query, candidates=candidates) == expected, query


@pytest.mark.parametrize("domain", ["custom", "org", "geo"])
def test_snap_gives_no_own_record_for_a_text_with_another_word(domain):
    names = ["Vitamin C", "Kibera School", "Uhuru Hospital", "St Mary's General Clinic"]
    records = [{"name": name} for name in names]
    with Resolver.from_records(records, name="name", domain=domain, cache=False) as own:
        for query, expected in (
            ("Vitamin A", None),
            ("Kibera Girls School", None),
            ("Kibera School, Nairobi", None),
            ("Uhuru", "Uhuru Hospital"),
            ("Saint Mary's General Clinic", "St Mary's General Clinic"),
            ("Uhuru Hospital (UH)", "Uhuru Hospital"),
        ):
            assert own.snap(query=query, candidates=names) == expected, query
        # A larger distance asks for loose matches.
        loose = own.snap(query="Vitamin A", candidates=names, max_distance=0.6)
        assert loose == "Vitamin C"


def test_snap_reads_the_beginning_of_a_word_as_that_word():
    names = ["Nairobi General Hospital", "University of Nairobi", "Kibera Prim. School"]
    names += ["Falkland Islands", "Main Street Clinic", "Ward I Clinic"]
    with Resolver.from_records(
        [{"name": name} for name in names], name="name", cache=False
    ) as own:
        for query, expected in (
            ("Nairobi Gen. Hospital", names[0]),
            ("Nairobi Gen Hospital", names[0]),
            ("Univ. of Nairobi", names[1]),
            ("Univ of Nairobi", names[1]),
            ("Kibera Primary School", names[2]),
            ("Nairobi Mat. Hospital", None),
            ("Nairobi Mat Hospital", None),
            ("Main St Clinic", "Main Street Clinic"),
            ("Ward E Clinic", None),
            # Two letters are too few.
            ("Ki Prim. School", None),
            # "Falklandi" is one word misspelt, and not the beginning of two.
            ("FalklandI slads", "Falkland Islands"),
        ):
            assert own.snap(query=query, candidates=names) == expected, query


def test_snap_does_not_choose_by_the_order_of_the_catalogue():
    names = ["Kawempe Clinic North", "Kawempe Clinic South"]
    for stored in (names, names[::-1]):
        with Resolver.from_records([{"name": n} for n in stored], name="name") as own:
            assert own.snap(query="Kawempe Clinic", candidates=names) is None
            assert own.snap(query="Kawempe Clinic Nroth", candidates=names) == names[0]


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

    from resolvekit._core.api.search.snap import _snap_dispatch
    from resolvekit._core.model import CandidateSummary, MatchTier

    leader = CandidateSummary(entity_id="x/a", score=0.9, match_tier=MatchTier.FTS)
    second = CandidateSummary(entity_id="x/b", score=0.8, match_tier=MatchTier.FTS)
    resolver = MagicMock()
    resolver._query_preparer.effective_context.return_value.as_of = None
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


def _two_pack_runner(geo_store, org_store):
    from resolvekit._core.engine.multi_runner import MultiPackRunner
    from resolvekit._packs.geo.pack import GeoPack
    from resolvekit._packs.org.pack import OrgPack

    return MultiPackRunner(
        {"geo": GeoPack(), "org": OrgPack()},
        {"geo": geo_store, "org": org_store},
    )


def _springfields():
    from resolvekit._core.model import EntityRecord
    from tests.conftest import MockEntityStore

    return MockEntityStore(
        entities={
            entity_id: EntityRecord(
                entity_id=entity_id,
                entity_type="geo.city",
                canonical_name="Springfield",
                canonical_name_norm="springfield",
                country_code=country,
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


def _candidate(entity_id, tier, score):
    from resolvekit._core.model import (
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
        retrieval=RetrievalSummary(best_source="test", best_raw_score=score),
        scores=ScoreSummary(raw_score=score, calibrated_score=score),
    )


def test_ranked_packs_merge_by_tier_then_normalized_score():
    from resolvekit._core.engine.interfaces import PipelineResult, ScoreBand
    from resolvekit._core.model import MatchTier, ResolutionResult, ResolutionStatus
    from tests.conftest import MockEntityStore

    runner = _two_pack_runner(MockEntityStore(), MockEntityStore())
    runner._score_bands = {
        "geo": ScoreBand(0.95, 0.9, 0.5),
        "org": ScoreBand(0.6, 0.4, 0.2),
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


def test_snap_loads_no_records_for_the_hits_it_ranks(monkeypatch):
    from resolvekit._core.api.search import ranked

    with Resolver.auto(warm=False) as resolver:

        def refuse(*_):
            raise AssertionError("snap loaded display records")

        monkeypatch.setattr(ranked, "_ranked_records", refuse)
        assert resolver.snap(query="Germny", candidates=["country/DEU"])
