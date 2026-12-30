"""Tests for GeoFuzzyRetrievalSource."""

import tempfile
from pathlib import Path


class TestGeoFuzzyRetrievalSource:
    def test_source_properties(self):
        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )

        source = GeoFuzzyRetrievalSource()
        assert source.name == "geo_fuzzy_retrieval"

    def test_retrieves_candidates(self):
        """The source runs in the retrieval phase."""
        from resolvekit._core.engine.interfaces import SourcePhase
        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )

        source = GeoFuzzyRetrievalSource()
        assert source.phase is SourcePhase.RETRIEVE

    def test_no_dict_returns_empty(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = GeoFuzzyRetrievalSource()
        assert source._sym_spell is None

        query = Query(
            raw_text="Untied States",
            normalized=NormalizedText(
                original="Untied States", normalized="untied states"
            ),
        )
        ctx = GenerationContext(
            query=query,
            context=ResolutionContext(),
            store=MockStore(),
            budget=10,
            trace=NullTraceSink(),
        )
        evidence = source.generate(ctx)
        assert evidence == []

    def test_short_query_returns_empty(self):
        """Queries shorter than min_query_length are skipped."""
        pytest = __import__("pytest")
        try:
            import symspellpy  # noqa: F401
        except ImportError:
            pytest.skip("symspellpy not installed")

        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("us\t100\n")
            dict_path = f.name

        try:
            source = GeoFuzzyRetrievalSource(dictionary_path=dict_path)
            query = Query(
                raw_text="US",
                normalized=NormalizedText(original="US", normalized="us"),
            )
            ctx = GenerationContext(
                query=query,
                context=ResolutionContext(),
                store=MockStore(),
                budget=10,
                trace=NullTraceSink(),
            )
            evidence = source.generate(ctx)
            assert evidence == []
        finally:
            Path(dict_path).unlink()

    def test_exact_query_returns_empty(self):
        """A query whose words all correct to themselves returns nothing.

        Other sources handle the unchanged phrase.
        """
        pytest = __import__("pytest")
        try:
            import symspellpy  # noqa: F401
        except ImportError:
            pytest.skip("symspellpy not installed")

        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )

        class MockStore(EntityStore):
            called = False

            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                MockStore.called = True
                return ["country/USA"]

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("united\t1000000\n")
            f.write("states\t1000000\n")
            dict_path = f.name

        try:
            source = GeoFuzzyRetrievalSource(dictionary_path=dict_path)
            query = Query(
                raw_text="United States",
                normalized=NormalizedText(
                    original="United States", normalized="united states"
                ),
            )
            ctx = GenerationContext(
                query=query,
                context=ResolutionContext(),
                store=MockStore(),
                budget=10,
                trace=NullTraceSink(),
            )
            evidence = source.generate(ctx)
            assert evidence == []
            assert MockStore.called is False
        finally:
            Path(dict_path).unlink()

    def test_typo_query_finds_corrected_entity_via_exact_lookup(self):
        pytest = __import__("pytest")
        try:
            import symspellpy  # noqa: F401
        except ImportError:
            pytest.skip("symspellpy not installed")

        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                # Only return a match for the corrected phrase
                if value_norm == "united states":
                    return ["country/USA"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        # The dictionary holds single words, which correct "untied" to "united".
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("united\t1000000\n")
            f.write("states\t1000000\n")
            dict_path = f.name

        try:
            source = GeoFuzzyRetrievalSource(dictionary_path=dict_path)

            query = Query(
                raw_text="Untied States",
                normalized=NormalizedText(
                    original="Untied States", normalized="untied states"
                ),
            )
            ctx = GenerationContext(
                query=query,
                context=ResolutionContext(),
                store=MockStore(),
                budget=10,
                trace=NullTraceSink(),
            )
            evidence = source.generate(ctx)

            assert len(evidence) == 1
            ev = evidence[0]
            assert ev.entity_id == "country/USA"
            assert ev.source_name == "geo_fuzzy_retrieval"
            assert ev.matched_field == "fuzzy_retrieval"
            assert ev.matched_value == "united states"
            assert ev.raw_score is not None
            assert 0.0 < ev.raw_score <= 1.0
        finally:
            Path(dict_path).unlink()

    def test_typo_query_falls_back_to_fts_when_no_exact_match(self):
        pytest = __import__("pytest")
        try:
            import symspellpy  # noqa: F401
        except ImportError:
            pytest.skip("symspellpy not installed")

        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                if "united" in query_norm:
                    return [("country/USA", 0.85, 1)]
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("united\t1000000\n")
            f.write("states\t1000000\n")
            dict_path = f.name

        try:
            source = GeoFuzzyRetrievalSource(dictionary_path=dict_path)

            query = Query(
                raw_text="Untied States",
                normalized=NormalizedText(
                    original="Untied States", normalized="untied states"
                ),
            )
            ctx = GenerationContext(
                query=query,
                context=ResolutionContext(),
                store=MockStore(),
                budget=10,
                trace=NullTraceSink(),
            )
            evidence = source.generate(ctx)

            assert len(evidence) == 1
            ev = evidence[0]
            assert ev.entity_id == "country/USA"
            assert ev.source_name == "geo_fuzzy_retrieval"
            assert ev.matched_field == "fuzzy_retrieval"
            assert ev.matched_value == "united states"
        finally:
            Path(dict_path).unlink()

    def test_respects_budget(self):
        pytest = __import__("pytest")
        try:
            import symspellpy  # noqa: F401
        except ImportError:
            pytest.skip("symspellpy not installed")

        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                return [f"geo/{i}" for i in range(20)]

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("united\t1000000\n")
            f.write("states\t1000000\n")
            dict_path = f.name

        try:
            source = GeoFuzzyRetrievalSource(dictionary_path=dict_path)

            query = Query(
                raw_text="Untied States",
                normalized=NormalizedText(
                    original="Untied States", normalized="untied states"
                ),
            )
            budget = 5
            ctx = GenerationContext(
                query=query,
                context=ResolutionContext(),
                store=MockStore(),
                budget=budget,
                trace=NullTraceSink(),
            )
            evidence = source.generate(ctx)
            assert len(evidence) <= budget
        finally:
            Path(dict_path).unlink()

    def test_geo_pack_includes_source(self):
        from resolvekit._packs.geo import GeoPack
        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )

        pack = GeoPack()
        source_types = [type(s) for s in pack.sources]
        assert GeoFuzzyRetrievalSource in source_types

    def test_geo_pack_fuzzy_retrieval_before_fuzzy_reranker(self):
        from resolvekit._packs.geo import GeoPack
        from resolvekit._packs.geo.sources.fuzzy import GeoFuzzySource
        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )

        pack = GeoPack()
        names = [s.name for s in pack.sources]
        assert "geo_fuzzy_retrieval" in names
        assert "geo_fuzzy" in names
        assert names.index("geo_fuzzy_retrieval") < names.index("geo_fuzzy")

        source_types = [type(s) for s in pack.sources]
        retrieval_idx = source_types.index(GeoFuzzyRetrievalSource)
        reranker_idx = source_types.index(GeoFuzzySource)
        assert retrieval_idx < reranker_idx
