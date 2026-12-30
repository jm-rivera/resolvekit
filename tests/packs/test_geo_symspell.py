"""Tests for GeoSymSpellSource."""

import tempfile
from pathlib import Path
from unittest.mock import Mock

from resolvekit._core.engine.tier_utils import SPELLING_EDITS_SIGNAL


class TestGeoSymSpellSource:
    def test_source_properties(self):
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        source = GeoSymSpellSource()
        assert source.name == "geo_symspell"

    def test_finds_with_prefix_search_fallback(self):
        """When no dictionary is provided, falls back to prefix search."""
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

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
                return {
                    entity_id: Mock(names=[Mock(value_norm="united states")])
                    for entity_id in entity_ids
                }

            def search_prefix(self, query_norm, field, limit=10):
                if query_norm.startswith("unti"):
                    return [("country/USA", 1.0, 1)]
                return []

        source = GeoSymSpellSource()
        query = Query(
            raw_text="Untied States",  # A typo whose prefix "unti" matches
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
        assert evidence[0].entity_id == "country/USA"
        assert evidence[0].source_name == "geo_symspell"
        # The names found are corrections of the text.
        assert evidence[0].matched_value == "united states"
        assert evidence[0].signals == {SPELLING_EDITS_SIGNAL: 1.0}

    def test_skips_short_queries(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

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

            def search_prefix(self, query_norm, field, limit=10):
                # Should not be called for short queries
                return [("should/not/reach", 1.0, 1)]

        source = GeoSymSpellSource()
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

        assert len(evidence) == 0

    def test_skips_code_like_queries(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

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

            def search_prefix(self, query_norm, field, limit=10):
                raise AssertionError("code-like query should bypass symspell fallback")

        source = GeoSymSpellSource()
        query = Query(
            raw_text="wikidata:Q35",
            normalized=NormalizedText(
                original="wikidata:Q35", normalized="wikidata:q35"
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
        assert len(evidence) == 0

    def test_respects_budget_limit(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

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
                return {
                    entity_id: Mock(names=[Mock(value_norm="united states")])
                    for entity_id in entity_ids
                }

            def search_prefix(self, query_norm, field, limit=10):
                all_results = [
                    ("country/USA", 1.0, 1),
                    ("country/GBR", 0.9, 2),
                    ("country/CAN", 0.8, 3),
                ]
                return all_results[:limit]

        source = GeoSymSpellSource()
        query = Query(
            raw_text="United",
            normalized=NormalizedText(original="United", normalized="united"),
        )

        # The budget of 2 is passed to the store.
        ctx = GenerationContext(
            query=query,
            context=ResolutionContext(),
            store=MockStore(),
            budget=2,
            trace=NullTraceSink(),
        )
        evidence = source.generate(ctx)

        assert len(evidence) == 2

    def test_applies_discount_to_prefix_scores(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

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
                return {
                    entity_id: Mock(names=[Mock(value_norm="united states")])
                    for entity_id in entity_ids
                }

            def search_prefix(self, query_norm, field, limit=10):
                return [("country/USA", 1.0, 1)]  # Base score 1.0

        source = GeoSymSpellSource()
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

        assert len(evidence) == 1
        assert evidence[0].raw_score < 1.0


class TestGeoSymSpellSourceWithDictionary:
    def test_loads_dictionary_from_file(self):
        pytest = __import__("pytest")
        try:
            import symspellpy  # noqa: F401
        except ImportError:
            pytest.skip("symspellpy not installed")

        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False
        ) as dict_file:
            dict_file.write("united states\t1000000\n")
            dict_file.write("united kingdom\t500000\n")
            dict_file.write("canada\t400000\n")
            dict_path = dict_file.name

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)
            # The index is built on first use.
            assert source._sym_spell is None
            source._ensure_built()
            assert source._sym_spell is not None
        finally:
            Path(dict_path).unlink()

    def test_typo_correction_with_edit_distance_scoring(self):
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
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False
        ) as dict_file:
            dict_file.write("united states\t1000000\n")
            dict_file.write("united kingdom\t500000\n")
            dict_path = dict_file.name

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                if value_norm == "united states":
                    return ["country/USA"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

            def search_prefix(self, query_norm, field, limit=10):
                return []

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)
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

            # A distance-1 correction to an exact-name term emits two records,
            # the symspell hit and a promoted exact_name hit.
            assert len(evidence) == 2
            assert all(ev.entity_id == "country/USA" for ev in evidence)
            assert all(ev.matched_value == "united states" for ev in evidence)
            # The score at edit distance 1 is 0.9 - 0.15 = 0.75.
            assert all(0.7 <= ev.raw_score <= 0.8 for ev in evidence)
            source_names = {ev.source_name for ev in evidence}
            assert "geo_symspell" in source_names
            assert any(name.endswith("exact_name") for name in source_names)
        finally:
            Path(dict_path).unlink()

    def test_respects_edit_distance_limit(self):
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
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False
        ) as dict_file:
            dict_file.write("united states\t1000000\n")
            dict_path = dict_file.name

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                if value_norm == "united states":
                    return ["country/USA"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

            def search_prefix(self, query_norm, field, limit=10):
                return []

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path, max_edit_distance=1)

            query_close = Query(
                raw_text="Untied States",
                normalized=NormalizedText(
                    original="Untied States", normalized="untied states"
                ),
            )
            ctx_close = GenerationContext(
                query=query_close,
                context=ResolutionContext(),
                store=MockStore(),
                budget=10,
                trace=NullTraceSink(),
            )
            evidence_close = source.generate(ctx_close)
            # One edit gives two records, as the corrected term is an exact name.
            assert len(evidence_close) == 2
            assert all(ev.entity_id == "country/USA" for ev in evidence_close)

            query_far = Query(
                raw_text="Xyzabc States",
                normalized=NormalizedText(
                    original="Xyzabc States", normalized="xyzabc states"
                ),
            )
            ctx_far = GenerationContext(
                query=query_far,
                context=ResolutionContext(),
                store=MockStore(),
                budget=10,
                trace=NullTraceSink(),
            )
            evidence_far = source.generate(ctx_far)
            assert len(evidence_far) == 0
        finally:
            Path(dict_path).unlink()

    def test_skips_when_correction_equals_original(self):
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
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False
        ) as dict_file:
            dict_file.write("united states\t1000000\n")
            dict_path = dict_file.name

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                if value_norm == "united states":
                    return ["country/USA"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

            def search_prefix(self, query_norm, field, limit=10):
                return []

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)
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

            # Exact sources handle exact matches.
            assert len(evidence) == 0
        finally:
            Path(dict_path).unlink()

    def test_graceful_fallback_when_symspellpy_not_available(
        self, monkeypatch, tmp_path
    ):
        """The source uses prefix search when symspellpy cannot be imported."""
        import sys

        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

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
                return {
                    entity_id: Mock(names=[Mock(value_norm="united states")])
                    for entity_id in entity_ids
                }

            def search_prefix(self, query_norm, field, limit=10):
                return [("country/USA", 0.9, 1)]

        # The index module imports symspellpy, so drop it to make it import again.
        monkeypatch.setitem(sys.modules, "symspellpy", None)
        monkeypatch.delitem(
            sys.modules, "resolvekit._shared.sources._symspell_index", raising=False
        )

        dictionary = tmp_path / "symspell.dict"
        dictionary.write_text("united states\t10\n", encoding="utf-8")
        source = GeoSymSpellSource(dictionary_path=str(dictionary))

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

        assert len(evidence) == 1
        assert evidence[0].entity_id == "country/USA"

    def test_load_dictionary_method(self):
        """load_dictionary() queues a path and _ensure_built() builds the index."""
        pytest = __import__("pytest")
        try:
            import symspellpy  # noqa: F401
        except ImportError:
            pytest.skip("symspellpy not installed")

        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False
        ) as dict_file:
            dict_file.write("test term\t100\n")
            dict_path = dict_file.name

        try:
            source = GeoSymSpellSource()
            assert source._sym_spell is None

            source.load_dictionary(dict_path)
            assert source._sym_spell is None

            source._ensure_built()
            assert source._sym_spell is not None
        finally:
            Path(dict_path).unlink()

    def test_tab_separated_dictionary(self):
        pytest = __import__("pytest")
        try:
            import symspellpy  # noqa: F401
        except ImportError:
            pytest.skip("symspellpy not installed")

        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False
        ) as dict_file:
            dict_file.write("united states\t1000000\n")
            dict_file.write("canada\t500000\n")
            dict_path = dict_file.name

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)
            source._ensure_built()
            assert source._sym_spell is not None
            from symspellpy import Verbosity

            suggestions = source._sym_spell.lookup(
                "united states", Verbosity.CLOSEST, max_edit_distance=2
            )
            assert len(suggestions) > 0
            assert suggestions[0].term == "united states"
        finally:
            Path(dict_path).unlink()

    def test_compound_lookup_fallback_for_multiword_typos(self):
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
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        # The dictionary holds single words, so lookup_compound can correct each.
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False
        ) as dict_file:
            dict_file.write("united\t1000000\n")
            dict_file.write("states\t1000000\n")
            dict_path = dict_file.name

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                if value_norm == "united states":
                    return ["country/USA"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

            def search_prefix(self, query_norm, field, limit=10):
                return []

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)

            # "untied staets" has per-word typos that together exceed
            # max_edit_distance=2 for lookup(), so only lookup_compound() can fix it.
            query = Query(
                raw_text="Untied Staets",
                normalized=NormalizedText(
                    original="Untied Staets", normalized="untied staets"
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
            assert evidence[0].entity_id == "country/USA"
            assert evidence[0].matched_value == "united states"
            assert evidence[0].source_name == "geo_symspell"
        finally:
            Path(dict_path).unlink()

    def test_space_separated_dictionary(self):
        pytest = __import__("pytest")
        try:
            import symspellpy  # noqa: F401
        except ImportError:
            pytest.skip("symspellpy not installed")

        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False
        ) as dict_file:
            dict_file.write("world bank 500000\n")
            dict_file.write("european union 400000\n")
            dict_file.write("canada 300000\n")
            dict_path = dict_file.name

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)
            source._ensure_built()
            assert source._sym_spell is not None
            from symspellpy import Verbosity

            suggestions = source._sym_spell.lookup(
                "world bank", Verbosity.CLOSEST, max_edit_distance=2
            )
            assert len(suggestions) > 0
            assert suggestions[0].term == "world bank"

            suggestions = source._sym_spell.lookup(
                "european union", Verbosity.CLOSEST, max_edit_distance=2
            )
            assert len(suggestions) > 0
            assert suggestions[0].term == "european union"

            suggestions = source._sym_spell.lookup(
                "canada", Verbosity.CLOSEST, max_edit_distance=2
            )
            assert len(suggestions) > 0
            assert suggestions[0].term == "canada"
        finally:
            Path(dict_path).unlink()
