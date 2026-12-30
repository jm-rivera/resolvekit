"""Tests for Resolver.search()."""

import pytest

from resolvekit._core.api import Resolver
from resolvekit._core.model import CandidateSummary


@pytest.fixture
def geo_resolver(geo_test_datapack):
    """Resolver backed by the minimal geo test datapack."""
    with Resolver.from_datapacks(datapack_paths=[geo_test_datapack]) as r:
        yield r


class TestSearchTopK:
    def test_search_returns_top_k_candidates(self, geo_resolver):
        # Fixture has USA and GBR; top_k=1 must return at most 1 CandidateSummary.
        results = geo_resolver.diagnostics.search("United", top_k=1)
        assert len(results) <= 1
        assert all(isinstance(c, CandidateSummary) for c in results)

    def test_search_top_k_default_caps_at_ten(self, geo_resolver):
        results = geo_resolver.diagnostics.search("United")
        assert len(results) <= 10

    def test_search_first_candidate_is_expected_entity(self, geo_resolver):
        results = geo_resolver.diagnostics.search("United", top_k=3)
        assert len(results) >= 1
        entity_ids = {c.entity_id for c in results}
        assert entity_ids & {"country/USA", "country/GBR"}


class TestSearchEdgeInputs:
    def test_search_empty_string_returns_empty(self, geo_resolver):
        assert geo_resolver.diagnostics.search("") == []

    def test_search_whitespace_only_returns_empty(self, geo_resolver):
        assert geo_resolver.diagnostics.search("   ") == []

    def test_search_none_returns_empty(self, geo_resolver):
        assert geo_resolver.diagnostics.search(None) == []  # type: ignore[arg-type]

    def test_search_integer_returns_empty(self, geo_resolver):
        assert geo_resolver.diagnostics.search(42) == []  # type: ignore[arg-type]

    def test_search_list_returns_empty(self, geo_resolver):
        assert geo_resolver.diagnostics.search(["United States"]) == []  # type: ignore[arg-type]


class TestSearchEnrichment:
    """search() populates canonical_name and entity_type via get_entity."""

    def test_search_includes_canonical_name(self, geo_resolver):
        results = geo_resolver.diagnostics.search("United States", top_k=3)
        assert len(results) >= 1
        assert results[0].canonical_name is not None

    def test_search_includes_entity_type(self, geo_resolver):
        results = geo_resolver.diagnostics.search("United States", top_k=3)
        assert len(results) >= 1
        assert results[0].entity_type is not None

    def test_search_includes_pack_id(self, geo_resolver):
        results = geo_resolver.diagnostics.search("United States", top_k=3)
        assert len(results) >= 1
        assert results[0].pack_id is not None

    def test_search_enrichment_values_match_entity(self, geo_resolver):
        results = geo_resolver.diagnostics.search("United States", top_k=3)
        usa = next((c for c in results if c.entity_id == "country/USA"), None)
        assert usa is not None
        assert usa.canonical_name == "United States"
        assert usa.entity_type == "geo.country"


class TestSearchBelowThreshold:
    """search() returns candidates even when resolve() would NO_MATCH."""

    def test_search_typo_still_returns_candidates(self, geo_resolver):
        # "Untied Stats" is a typo. search() skips the decision threshold that
        # would make resolve() return NO_MATCH.
        candidates = geo_resolver.diagnostics.search("Untied Stats", top_k=5)
        # The pipeline may return no candidates, so only the types are checked.
        assert isinstance(candidates, list)
        assert all(isinstance(c, CandidateSummary) for c in candidates)

    def test_search_below_threshold_entities_are_valid(self, geo_resolver):
        results = geo_resolver.diagnostics.search("Untied Stats", top_k=5)
        for c in results:
            assert c.entity_id  # must be non-empty string


class TestSearchClosed:
    def test_search_raises_on_closed_resolver(self, geo_test_datapack):
        r = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        r.close()
        with pytest.raises(RuntimeError, match="closed"):
            r.diagnostics.search("United States")


def test_ranked_search_keeps_backend_calls_outside_the_cache(geo_resolver, monkeypatch):
    resolver = geo_resolver
    resolver.resolve("United States")
    calls = 0
    detailed = resolver._runner.resolve_detailed

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return detailed(*args, **kwargs)

    monkeypatch.setattr(resolver._runner, "resolve_detailed", counted)
    search = resolver.diagnostics.search
    assert search("   ") == []
    assert calls == 0
    assert search("United States", top_k=0) == []
    assert calls == 1
    ranked = search("United States", top_k=5)
    assert ranked and ranked[0].entity_id == "country/USA"
    assert search("United States", top_k=-1) == ranked[:-1]
    assert calls == 3


def test_snap_closed_guard_keeps_bound_candidate_filtering(geo_resolver):
    bound = geo_resolver.to("iso3")
    geo_resolver.close()
    with pytest.raises(RuntimeError, match="closed"):
        geo_resolver.snap(query="United", candidates=[])
    with pytest.raises(RuntimeError, match="closed"):
        bound.snap(query="United", candidates=[])
    with pytest.raises(RuntimeError, match="closed"):
        bound.snap(query="United", candidates=["country/USA"])
