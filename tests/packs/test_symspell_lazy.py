"""Tests for lazy SymSpell index build, thread safety, and lite preset."""

import contextlib
import json
import shutil
import sqlite3
import tempfile
import threading
from pathlib import Path

import pytest

import resolvekit
from resolvekit import Resolver
from resolvekit._core import registry
from resolvekit._packs.geo import GeoPack
from tests.packs.sources import find_source


class TestSymSpellLazyBuild:
    def test_index_not_built_at_construction(self):
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("france\t100\n")
            dict_path = f.name

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)
            assert source._sym_spell is None, (
                "SymSpell index must not be built at construction time"
            )
            assert not source._build_attempted
        finally:
            Path(dict_path).unlink(missing_ok=True)

    def test_index_built_after_ensure_built(self):
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("france\t100\n")
            dict_path = f.name

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)
            source._ensure_built()
            assert source._sym_spell is not None
            assert source._build_attempted
        finally:
            Path(dict_path).unlink(missing_ok=True)

    def test_index_built_on_first_generate(self):
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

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
                if value_norm == "france":
                    return ["country/FRA"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

            def search_prefix(self, query_norm, field, limit=10):
                return []

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("france\t100\n")
            dict_path = f.name

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)
            assert source._sym_spell is None

            query = Query(
                raw_text="Frannce",
                normalized=NormalizedText(original="Frannce", normalized="frannce"),
            )
            ctx = GenerationContext(
                query=query,
                context=ResolutionContext(),
                store=MockStore(),
                budget=10,
                trace=NullTraceSink(),
            )
            source.generate(ctx)

            assert source._sym_spell is not None
        finally:
            Path(dict_path).unlink(missing_ok=True)

    def test_index_identical_to_eager_build(self):
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

        from symspellpy import SymSpell, Verbosity

        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        terms = ["france\t100", "germany\t80", "nigeria\t60"]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("\n".join(terms) + "\n")
            dict_path = f.name

        try:
            # Reference index, built directly.
            eager = SymSpell(max_dictionary_edit_distance=2, prefix_length=7)
            eager.load_dictionary(
                dict_path, term_index=0, count_index=1, separator="\t"
            )

            source = GeoSymSpellSource(dictionary_path=dict_path)
            source._ensure_built()
            lazy = source._sym_spell

            for typo in ("frannce", "gerrmany", "nigeeria"):
                eager_suggestions = {
                    s.term
                    for s in eager.lookup(typo, Verbosity.CLOSEST, max_edit_distance=2)
                }
                lazy_suggestions = {
                    s.term
                    for s in lazy.lookup(typo, Verbosity.CLOSEST, max_edit_distance=2)
                }
                assert eager_suggestions == lazy_suggestions, (
                    f"Mismatch for '{typo}': eager={eager_suggestions}, lazy={lazy_suggestions}"
                )
        finally:
            Path(dict_path).unlink(missing_ok=True)

    def test_extra_dicts_merged_before_build(self):
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f1:
            f1.write("france\t100\n")
            path1 = f1.name
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f2:
            f2.write("nigeria\t80\n")
            path2 = f2.name

        try:
            source = GeoSymSpellSource(dictionary_path=path1)
            source.load_additional_dictionary(path2)

            assert source._sym_spell is None
            assert path2 in source._extra_dict_paths

            source._ensure_built()
            assert source._sym_spell is not None
            from symspellpy import Verbosity

            sug1 = source._sym_spell.lookup(
                "frannce", Verbosity.CLOSEST, max_edit_distance=2
            )
            sug2 = source._sym_spell.lookup(
                "nigerria", Verbosity.CLOSEST, max_edit_distance=2
            )
            assert any(s.term == "france" for s in sug1)
            assert any(s.term == "nigeria" for s in sug2)
        finally:
            Path(path1).unlink(missing_ok=True)
            Path(path2).unlink(missing_ok=True)

    def test_no_dict_no_index(self):
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        source = GeoSymSpellSource(dictionary_path=None)
        source._ensure_built()
        assert source._sym_spell is None
        assert source._build_attempted  # attempted but found nothing

    def test_build_only_once(self):
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("france\t100\n")
            dict_path = f.name

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)
            source._ensure_built()
            first_instance = source._sym_spell

            source._ensure_built()
            assert source._sym_spell is first_instance
        finally:
            Path(dict_path).unlink(missing_ok=True)


class TestSymSpellThreadSafety:
    """Concurrent first queries must not build the index twice."""

    def test_concurrent_ensure_built_builds_once(self):
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("france\t100\ngermany\t80\n")
            dict_path = f.name

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)
            errors: list[Exception] = []
            instances: list[object] = []
            barrier = threading.Barrier(8)

            def worker():
                try:
                    barrier.wait()
                    source._ensure_built()
                    instances.append(source._sym_spell)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            assert not errors, f"Thread errors: {errors}"
            assert all(inst is not None for inst in instances)
            assert len({id(inst) for inst in instances}) == 1, (
                "All threads must share the same SymSpell instance"
            )
        finally:
            Path(dict_path).unlink(missing_ok=True)


class TestSymSpellShareFrom:
    """Tests for share_symspell_from() used by GeoPack to share one index."""

    def test_shared_source_borrows_provider_instance(self):
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("france\t100\n")
            dict_path = f.name

        try:
            provider = GeoSymSpellSource(dictionary_path=dict_path)
            borrower = GeoFuzzyRetrievalSource(dictionary_path=None)
            borrower.share_symspell_from(provider)

            assert provider._sym_spell is None
            assert borrower._sym_spell is None

            borrower._ensure_built()

            assert borrower._sym_spell is not None
            assert provider._sym_spell is borrower._sym_spell
        finally:
            Path(dict_path).unlink(missing_ok=True)

    def test_geo_pack_shares_index_between_sources(self):
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

        from resolvekit._packs.geo import GeoPack

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("france\t100\n")
            dict_path = f.name

        try:
            pack = GeoPack(symspell_dict_paths_small=[dict_path])
            sym_src = find_source(pack, "geo_symspell")
            fuz_src = find_source(pack, "geo_fuzzy_retrieval")
            assert sym_src is not None and fuz_src is not None

            sym_src._ensure_built()
            fuz_src._ensure_built()

            assert sym_src._sym_spell is not None
            assert fuz_src._sym_spell is sym_src._sym_spell
        finally:
            Path(dict_path).unlink(missing_ok=True)


class TestSymSpellPerTierIndexes:
    """SymSpell indexes per tier group.

    The SMALL index covers countries, admin1, regions, continents and
    continental unions. The LARGE index covers admin2-5 and cities (about 720k
    terms) and is built only when large-tier data is loaded and a fuzzy query
    reaches it. Both use prefix_length=7 and max_edit_distance=2.
    """

    def test_small_source_uses_full_params(self):
        from resolvekit._packs.geo import GeoPack

        pack = GeoPack()
        sym_src = find_source(pack, "geo_symspell")
        assert sym_src is not None
        assert sym_src._prefix_len == 7
        assert sym_src._max_edit == 2

    def test_no_large_source_when_no_large_paths(self):
        from resolvekit._packs.geo import GeoPack

        pack = GeoPack()
        assert find_source(pack, "geo_symspell_large") is None
        assert find_source(pack, "geo_fuzzy_retrieval_large") is None

    def test_large_source_created_when_large_paths_provided(self, tmp_path):
        from resolvekit._packs.geo import GeoPack

        large_dict = tmp_path / "large.txt"
        large_dict.write_text("karachi\t1000\n")
        pack = GeoPack(symspell_dict_paths_large=[str(large_dict)])
        assert find_source(pack, "geo_symspell_large") is not None
        assert find_source(pack, "geo_fuzzy_retrieval_large") is not None

    def test_large_source_uses_full_params(self, tmp_path):
        import pytest

        pytest.importorskip("symspellpy")

        from resolvekit._packs.geo import GeoPack

        large_dict = tmp_path / "large.txt"
        large_dict.write_text("karachi\t1000\n")
        pack = GeoPack(symspell_dict_paths_large=[str(large_dict)])
        large_src = find_source(pack, "geo_symspell_large")
        assert large_src is not None
        assert large_src._prefix_len == 7
        assert large_src._max_edit == 2

    def test_large_source_has_large_tier_flag(self, tmp_path):
        from resolvekit._packs.geo import GeoPack

        large_dict = tmp_path / "large.txt"
        large_dict.write_text("karachi\t1000\n")
        pack = GeoPack(symspell_dict_paths_large=[str(large_dict)])
        large_src = find_source(pack, "geo_symspell_large")
        assert large_src is not None
        assert large_src._large_tier is True

    def test_small_source_large_tier_flag_false(self):
        from resolvekit._packs.geo import GeoPack

        pack = GeoPack()
        sym_src = find_source(pack, "geo_symspell")
        assert sym_src is not None
        assert sym_src._large_tier is False

    def test_both_indexes_lazy_at_construction(self, tmp_path):
        from resolvekit._packs.geo import GeoPack

        small_dict = tmp_path / "small.txt"
        small_dict.write_text("france\t100\n")
        large_dict = tmp_path / "large.txt"
        large_dict.write_text("paris\t1000\n")

        pack = GeoPack(
            symspell_dict_paths_small=[str(small_dict)],
            symspell_dict_paths_large=[str(large_dict)],
        )
        small_src = find_source(pack, "geo_symspell")
        large_src = find_source(pack, "geo_symspell_large")
        assert small_src is not None and large_src is not None
        assert not small_src._build_attempted
        assert not large_src._build_attempted

    def test_small_index_builds_independently_of_large(self, tmp_path):
        import pytest

        pytest.importorskip("symspellpy")

        from resolvekit._packs.geo import GeoPack

        small_dict = tmp_path / "small.txt"
        small_dict.write_text("france\t100\n")
        large_dict = tmp_path / "large.txt"
        large_dict.write_text("paris\t1000\n")

        pack = GeoPack(
            symspell_dict_paths_small=[str(small_dict)],
            symspell_dict_paths_large=[str(large_dict)],
        )
        small_src = find_source(pack, "geo_symspell")
        large_src = find_source(pack, "geo_symspell_large")
        assert small_src is not None and large_src is not None

        small_src._ensure_built()
        assert small_src._sym_spell is not None
        assert not large_src._build_attempted, (
            "Building the SMALL index must not trigger the LARGE index build"
        )


class TestSymSpellPerTierLoaderWiring:
    """Verify that pack_loader splits dict paths into SMALL / LARGE groups."""

    def _make_stub_loaded(self, module_id: str, symspell_path=None):
        """Return a minimal stub that satisfies _create_pack_instance's duck-typing."""
        _path = symspell_path

        class _StubLoaded:
            def __init__(self, mid: str) -> None:
                self.module_id = mid

            def artifact_path(self, artifact_type: str):
                if artifact_type == "symspell":
                    return _path
                return None

        return _StubLoaded(module_id)

    def test_small_only_load_no_large_source(self):
        from resolvekit._core.api.loading.pack_loader import _create_pack_instance
        from resolvekit._packs.geo import GeoPack

        all_loaded = [
            self._make_stub_loaded("geo.countries"),
            self._make_stub_loaded("geo.admin1"),
        ]
        pack = _create_pack_instance(GeoPack, all_loaded[0], all_loaded=all_loaded)
        sym_src = find_source(pack, "geo_symspell")
        assert sym_src is not None
        assert sym_src._prefix_len == 7
        assert sym_src._max_edit == 2
        assert find_source(pack, "geo_symspell_large") is None

    @pytest.mark.parametrize("subclassed", [False, True])
    def test_mixed_load_creates_separate_small_and_large_sources(
        self, tmp_path, monkeypatch, subclassed
    ):
        class GeoSubclass(GeoPack):
            """Inherits the rules but is built without a plan."""

        registry._ensure_builtin_factories()
        monkeypatch.setitem(
            registry._pack_factories, "geo", GeoSubclass if subclassed else GeoPack
        )
        tiers = {
            "geo_symspell": ["geo.countries", "geo.admin1"],
            "geo_symspell_large": [
                "geo.admin2",
                "geo.admin3",
                "geo.admin4",
                "geo.admin5",
                "geo.cities",
            ],
        }
        bundled = Path(resolvekit.__file__).parent / "_data" / "geo" / "continents"
        packs = []
        for module_id in (module for modules in tiers.values() for module in modules):
            pack = shutil.copytree(bundled, tmp_path / module_id)
            metadata = json.loads((pack / "metadata.json").read_text())
            metadata |= {"module_id": module_id, "datapack_id": module_id}
            metadata.pop("checksums")
            (pack / "metadata.json").write_text(json.dumps(metadata))
            # Two modules of a domain cannot hold the same entity.
            with contextlib.closing(sqlite3.connect(pack / "entities.sqlite")) as db:
                db.execute("DELETE FROM entities")
                db.commit()
            packs.append(pack)

        with Resolver.from_datapacks(datapack_paths=packs, warm=False) as resolver:
            for name, modules in tiers.items():
                source = find_source(resolver._runner._packs["geo"], name)
                assert source is not None
                assert source._prefix_len == 7
                assert source._max_edit == 2
                assert sorted([source._dict_path, *source._extra_dict_paths]) == [
                    str(tmp_path / module_id / "symspell.dict")
                    for module_id in sorted(modules)
                ]

    def test_large_only_load_routes_to_large_source(self):
        from resolvekit._core.api.loading.pack_loader import _create_pack_instance
        from resolvekit._packs.geo import GeoPack

        all_loaded = [
            self._make_stub_loaded("geo.admin2"),
            self._make_stub_loaded("geo.cities"),
        ]
        pack = _create_pack_instance(GeoPack, all_loaded[0], all_loaded=all_loaded)
        sym_src = find_source(pack, "geo_symspell")
        assert sym_src is not None
        # The stub has no dictionary paths, so no LARGE source is created.
        assert find_source(pack, "geo_symspell_large") is None


class TestEntityTypeHintSkipsLargeIndex:
    def test_country_typed_query_skips_large_index(self, tmp_path):
        import pytest

        pytest.importorskip("symspellpy")

        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo import GeoPack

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
                return []

        small_dict = tmp_path / "small.txt"
        small_dict.write_text("france\t100\n")
        large_dict = tmp_path / "large.txt"
        large_dict.write_text("paris\t1000\n")

        pack = GeoPack(
            symspell_dict_paths_small=[str(small_dict)],
            symspell_dict_paths_large=[str(large_dict)],
        )
        small_src = find_source(pack, "geo_symspell")
        large_src = find_source(pack, "geo_symspell_large")
        large_fuz_src = find_source(pack, "geo_fuzzy_retrieval_large")
        assert small_src is not None and large_src is not None

        query = Query(
            raw_text="Frannce",
            normalized=NormalizedText(original="Frannce", normalized="frannce"),
        )
        ctx = GenerationContext(
            query=query,
            context=ResolutionContext(entity_types=frozenset({"geo.country"})),
            store=MockStore(),
            budget=10,
            trace=NullTraceSink(),
        )
        large_src.generate(ctx)

        assert not large_src._build_attempted, (
            "LARGE index must not be built for a country-typed query"
        )
        if large_fuz_src is not None:
            large_fuz_src.generate(ctx)
            assert not large_fuz_src._build_attempted, (
                "LARGE fuzzy retrieval must not be built for a country-typed query"
            )

    def test_untyped_query_allows_large_index_to_build(self, tmp_path):
        import pytest

        pytest.importorskip("symspellpy")

        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo import GeoPack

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
                return []

        small_dict = tmp_path / "small.txt"
        small_dict.write_text("france\t100\n")
        large_dict = tmp_path / "large.txt"
        large_dict.write_text("paris\t1000\n")

        pack = GeoPack(
            symspell_dict_paths_small=[str(small_dict)],
            symspell_dict_paths_large=[str(large_dict)],
        )
        large_src = find_source(pack, "geo_symspell_large")
        assert large_src is not None

        query = Query(
            raw_text="Parris",
            normalized=NormalizedText(original="Parris", normalized="parris"),
        )
        ctx = GenerationContext(
            query=query,
            context=ResolutionContext(),
            store=MockStore(),
            budget=10,
            trace=NullTraceSink(),
        )
        large_src.generate(ctx)

        assert large_src._build_attempted, (
            "LARGE index must be built for an untyped fuzzy query"
        )

    def test_small_index_finds_country_typo_independently(self, tmp_path):
        import pytest

        pytest.importorskip("symspellpy")

        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.geo import GeoPack

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                if value_norm == "france":
                    return ["country/FRA"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

            def search_prefix(self, query_norm, field, limit=10):
                return []

        small_dict = tmp_path / "small.txt"
        small_dict.write_text("france\t100\n")
        pack = GeoPack(symspell_dict_paths_small=[str(small_dict)])

        assert find_source(pack, "geo_symspell_large") is None, (
            "No LARGE source when no large-tier paths provided"
        )

        small_src = find_source(pack, "geo_symspell")
        assert small_src is not None

        query = Query(
            raw_text="Frannce",
            normalized=NormalizedText(original="Frannce", normalized="frannce"),
        )
        ctx = GenerationContext(
            query=query,
            context=ResolutionContext(),
            store=MockStore(),
            budget=10,
            trace=NullTraceSink(),
        )
        evidence = small_src.generate(ctx)

        assert any(ev.entity_id == "country/FRA" for ev in evidence), (
            "SMALL index must correct 'frannce' -> 'france' and find country/FRA"
        )
        assert small_src._build_attempted


class TestSymSpellRaceAndFailure:
    """Tests for double-checked-locking correctness and failed-build degradation."""

    def test_concurrent_threads_never_see_none_index(self):
        """Threads racing the first build never read a half-built index.

        A delay inside _do_build widens the race window. The index must be built
        once.
        """
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

        import tempfile
        import threading
        import time
        from pathlib import Path

        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("france\t100\ngermany\t80\nitaly\t60\n")
            dict_path = f.name

        try:
            source = GeoSymSpellSource(dictionary_path=dict_path)

            original_do_build = source._do_build
            build_call_count = []
            build_lock = threading.Lock()

            def slow_do_build() -> None:
                with build_lock:
                    build_call_count.append(1)
                time.sleep(0.02)  # 20 ms window for racing threads
                original_do_build()

            source._do_build = slow_do_build  # type: ignore[method-assign]

            n_threads = 16
            barrier = threading.Barrier(n_threads)
            results: list[object] = []
            errors: list[Exception] = []

            def worker() -> None:
                try:
                    barrier.wait()
                    source._ensure_built()
                    # _sym_spell must be complete once _ensure_built() returns.
                    results.append(source._sym_spell)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(n_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            assert not errors, f"Thread errors: {errors}"
            assert all(r is not None for r in results), (
                "Some threads observed a None index after _ensure_built() returned"
            )
            assert len({id(r) for r in results}) == 1, (
                "All threads must share the same SymSpell instance"
            )
            assert len(build_call_count) == 1, (
                f"_do_build called {len(build_call_count)} times; expected exactly 1"
            )
        finally:
            Path(dict_path).unlink(missing_ok=True)

    def test_failed_build_does_not_wedge_subsequent_calls(self):
        """A raising _do_build() leaves the source degraded and usable.

        Later _ensure_built() calls do not retry or raise, and _sym_spell stays
        None.
        """
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        source = GeoSymSpellSource(dictionary_path="/nonexistent/path.txt")

        def failing_do_build() -> None:
            raise RuntimeError("simulated dict load failure")

        source._do_build = failing_do_build  # type: ignore[method-assign]

        # The first call may let the exception from _do_build escape.
        with contextlib.suppress(RuntimeError):
            source._ensure_built()

        assert source._build_attempted is True
        assert source._built is False
        assert source._sym_spell is None

        source._ensure_built()
        source._ensure_built()

        assert source._sym_spell is None, (
            "After a failed build, _sym_spell must remain None"
        )
        assert source._built is False, "After a failed build, _built must remain False"

    def test_shared_provider_build_is_race_safe(self):
        """Threads borrowing via share_symspell_from() never observe None.

        The borrower copies _sym_spell only after the provider's build completes.
        """
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

        import tempfile
        import threading
        from pathlib import Path

        from resolvekit._packs.geo.sources.fuzzy_retrieval import (
            GeoFuzzyRetrievalSource,
        )
        from resolvekit._packs.geo.sources.symspell import GeoSymSpellSource

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("france\t100\n")
            dict_path = f.name

        try:
            provider = GeoSymSpellSource(dictionary_path=dict_path)
            borrower = GeoFuzzyRetrievalSource(dictionary_path=None)
            borrower.share_symspell_from(provider)

            n_threads = 12
            barrier = threading.Barrier(n_threads)
            results: list[object] = []
            errors: list[Exception] = []

            def worker() -> None:
                try:
                    barrier.wait()
                    borrower._ensure_built()
                    results.append(borrower._sym_spell)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(n_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            assert not errors, f"Thread errors: {errors}"
            assert all(r is not None for r in results), (
                "Some threads observed a None index on the borrower"
            )
            assert len({id(r) for r in results}) == 1, (
                "All threads must see the same shared instance"
            )
        finally:
            Path(dict_path).unlink(missing_ok=True)


class TestAfterForkReset:
    """The after-fork hook frees build locks inherited by the child.

    A fork while another thread holds a source's build lock would leave the
    child's lock held for good. The test calls the hook directly, because a
    real mid-build fork cannot be timed.
    """

    def test_inflight_build_state_reset(self):
        """A source forked mid-build gets a fresh lock and rebuilds from scratch."""
        from resolvekit._shared.sources.symspell_base import SymSpellSource

        source = SymSpellSource(name="fork_test", domain="x")
        # The state a child inherits from a parent forked mid-build. The lock is
        # held by a thread that does not exist in the child.
        source._build_lock.acquire()
        source._build_attempted = True
        source._sym_spell = object()  # half-built sentinel
        wanted = source._wanted

        source._reset_after_fork()

        assert source._wanted is not wanted, "The event's lock may be held too"

        assert source._build_lock.acquire(blocking=False), (
            "Child must get a fresh, unheld build lock"
        )
        source._build_lock.release()
        assert source._build_attempted is False
        assert source._sym_spell is None, "Half-built index must be discarded"

    def test_built_index_kept(self):
        pytest = __import__("pytest")
        pytest.importorskip("symspellpy")

        from resolvekit._shared.sources.symspell_base import SymSpellSource

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("france\t100\n")
            dict_path = f.name

        try:
            source = SymSpellSource(
                name="fork_test_built", domain="x", dictionary_path=dict_path
            )
            source.warm()
            assert source._built is True
            built_instance = source._sym_spell

            source._reset_after_fork()

            assert source._built is True
            assert source._sym_spell is built_instance, (
                "A complete index must not be discarded by the fork reset"
            )
            assert source._build_lock.acquire(blocking=False)
            source._build_lock.release()
        finally:
            Path(dict_path).unlink(missing_ok=True)


class TestLitePreset:
    def test_lite_module_ids_attribute(self):
        from resolvekit._core.api.resolver import Resolver

        assert "geo.countries" in Resolver._LITE_GEO_MODULE_IDS
        assert "geo.admin2" not in Resolver._LITE_GEO_MODULE_IDS
        assert "geo.cities" not in Resolver._LITE_GEO_MODULE_IDS

    def test_lite_resolves_country(self):
        from resolvekit._core.api.resolver import Resolver

        r = Resolver.lite()
        try:
            result = r.resolve("United States")
            assert result.entity_id == "country/USA"
        finally:
            r.close()

    def test_lite_custom_module_ids(self):
        from resolvekit._core.api.resolver import Resolver

        r = Resolver.lite(module_ids=["geo.countries"])
        try:
            assert "geo" in r.domains
            result = r.resolve("France")
            assert result.entity_id == "country/FRA"
        finally:
            r.close()

    def test_lite_no_symspell_at_construction(self):
        """Resolver.lite() does not build the SymSpell index at construction.

        warm=False stops the background warm-up thread, which would build the
        index shortly after.
        """
        from resolvekit._core.api.resolver import Resolver

        r = Resolver.lite(warm=False)
        try:
            runner = r._runner
            geo_runner = getattr(runner, "_runners", {}).get("geo")
            if geo_runner is not None:
                for source in geo_runner._sources:
                    if source.name == "geo_symspell":
                        assert not source._build_attempted, (
                            "SymSpell index must not be built during lite() construction"
                        )
                        break
        finally:
            r.close()
