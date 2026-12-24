"""Tests for the compiled-index cache in SymSpellSource.

All tests use small synthetic tab-separated dict files in tmp_path — never real data.
The cache dir is redirected via monkeypatching so tests are fully isolated.
"""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

pytest.importorskip("symspellpy")

from resolvekit.shared.sources import _name_gap
from resolvekit.shared.sources._symspell_index import SymSpellIndex


def _make_dict(path, terms):
    """Write a tab-separated symspell dictionary to *path*."""
    path.write_text("".join(f"{term}\t{count}\n" for term, count in terms))


def _patch_cache_dir(monkeypatch, tmp_path):
    """Redirect get_cache_dir as imported by symspell_base to tmp_path/cache."""
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(
        "resolvekit.shared.sources.symspell_base.get_cache_dir",
        lambda: cache_dir,
    )
    monkeypatch.setattr(
        "resolvekit.shared.sources._symspell_cache._key_path",
        lambda: tmp_path / "local-state" / "cache-key",
    )
    return cache_dir


def _make_source(dict_path, name="test_ss", use_compiled_cache=True):
    from resolvekit.shared.sources.symspell_base import SymSpellSource

    return SymSpellSource(
        name=name,
        domain="x",
        dictionary_path=str(dict_path),
        use_compiled_cache=use_compiled_cache,
    )


class TestCompiledCacheCreate:
    def test_build_creates_exactly_one_file(self, tmp_path, monkeypatch):
        """Warming a source with use_compiled_cache=True creates one cache file."""
        cache_dir = _patch_cache_dir(monkeypatch, tmp_path)
        d = tmp_path / "dict.txt"
        _make_dict(d, [("france", 100), ("germany", 80)])

        source = _make_source(d)
        source.warm()

        compiled_dir = cache_dir / "compiled"
        files = list(compiled_dir.glob("symspell-test_ss-*.bin"))
        assert len(files) == 1, f"Expected 1 cache file, found: {files}"

    def test_no_file_when_cache_disabled(self, tmp_path, monkeypatch):
        """use_compiled_cache=False (default) must not create any artifacts."""
        cache_dir = _patch_cache_dir(monkeypatch, tmp_path)
        d = tmp_path / "dict.txt"
        _make_dict(d, [("france", 100)])

        source = _make_source(d, use_compiled_cache=False)
        source.warm()

        compiled_dir = cache_dir / "compiled"
        assert not compiled_dir.exists() or not list(
            compiled_dir.glob("symspell-test_ss-*.bin")
        ), "No cache files should be created when use_compiled_cache=False"


class TestCompiledCacheLoad:
    def test_second_instance_loads_from_cache_not_text(self, tmp_path, monkeypatch):
        """A fresh instance with identical paths loads from the cache, not text."""
        _patch_cache_dir(monkeypatch, tmp_path)
        d = tmp_path / "dict.txt"
        _make_dict(d, [("france", 100), ("germany", 80)])

        # Warm first instance to populate the cache.
        source1 = _make_source(d)
        source1.warm()

        # Now patch _load_dictionary_from_path to raise — it must NOT be called.
        monkeypatch.setattr(
            "resolvekit.shared.sources.symspell_base.SymSpellSource._load_dictionary_from_path",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("text load was invoked; should have loaded from cache")
            ),
        )

        source2 = _make_source(d)
        source2.warm()  # Must come from cache

        # Verify it actually works: lookup a corrected term.
        from symspellpy import Verbosity

        suggestions = source2._sym_spell.lookup(
            "frannce", Verbosity.CLOSEST, max_edit_distance=2
        )
        terms = {s.term for s in suggestions}
        assert "france" in terms, f"Expected 'france' in suggestions, got: {terms}"

    def test_cache_hit_same_lookup_results(self, tmp_path, monkeypatch):
        """A cache-loaded index produces the same lookup results as a text-built one."""
        _patch_cache_dir(monkeypatch, tmp_path)
        d = tmp_path / "dict.txt"
        _make_dict(d, [("france", 100), ("nigeria", 60)])

        from symspellpy import Verbosity

        # Text-built reference.
        source_text = _make_source(d, name="ref_ss", use_compiled_cache=False)
        source_text.warm()

        # Cached build (first build).
        source_cached1 = _make_source(d, name="cache_ss")
        source_cached1.warm()

        # Cache-loaded instance (second build with same params).
        source_cached2 = _make_source(d, name="cache_ss")
        source_cached2.warm()

        for typo in ("frannce", "nigerria"):
            ref = {
                s.term
                for s in source_text._sym_spell.lookup(
                    typo, Verbosity.CLOSEST, max_edit_distance=2
                )
            }
            cached = {
                s.term
                for s in source_cached2._sym_spell.lookup(
                    typo, Verbosity.CLOSEST, max_edit_distance=2
                )
            }
            assert ref == cached, (
                f"Lookup mismatch for '{typo}': text={ref}, cached={cached}"
            )


class TestCompiledCacheInvalidation:
    def test_modified_dict_triggers_rebuild_and_evicts_old(self, tmp_path, monkeypatch):
        """Modifying a dict file (size/mtime change) → new key, rebuild, old file removed."""
        cache_dir = _patch_cache_dir(monkeypatch, tmp_path)
        d = tmp_path / "dict.txt"
        _make_dict(d, [("france", 100)])

        # First build — creates cache entry.
        source1 = _make_source(d)
        source1.warm()
        compiled_dir = cache_dir / "compiled"
        files_before = list(compiled_dir.glob("symspell-test_ss-*.bin"))
        assert len(files_before) == 1
        first_file = files_before[0]

        # Modify the dict file (content + mtime change).
        _make_dict(d, [("france", 100), ("germany", 80), ("italy", 60)])
        # Ensure mtime changes even if the filesystem has coarse resolution.
        new_mtime = d.stat().st_mtime + 2
        os.utime(d, (new_mtime, new_mtime))

        # Second build — must detect the change, rebuild, and evict the old file.
        source2 = _make_source(d)
        source2.warm()

        files_after = list(compiled_dir.glob("symspell-test_ss-*.bin"))
        assert len(files_after) == 1, (
            f"Expected 1 cache file after rebuild, got: {files_after}"
        )
        assert files_after[0] != first_file, (
            "New cache file should have a different key"
        )
        assert not first_file.exists(), "Old cache file must be evicted"


class TestCompiledCacheCorruptFile:
    def test_corrupt_cache_falls_back_to_text_build(self, tmp_path, monkeypatch):
        """A corrupt cache file → graceful fallback to text build, query still works."""
        cache_dir = _patch_cache_dir(monkeypatch, tmp_path)
        d = tmp_path / "dict.txt"
        _make_dict(d, [("france", 100)])

        # Warm once to create the cache file, then corrupt it.
        source1 = _make_source(d)
        source1.warm()
        compiled_dir = cache_dir / "compiled"
        file = next(compiled_dir.glob("symspell-test_ss-*.bin"))
        file.write_bytes(b"not a valid cache at all!!!")

        # A new instance must survive the corrupt file and fall back to text build.
        source2 = _make_source(d)
        source2.warm()  # Must not raise

        assert source2._sym_spell is not None, (
            "After corrupt-cache fallback, _sym_spell must be set"
        )
        from symspellpy import Verbosity

        suggestions = source2._sym_spell.lookup(
            "frannce", Verbosity.CLOSEST, max_edit_distance=2
        )
        assert any(s.term == "france" for s in suggestions)


class TestCompiledCacheSaveFailure:
    def test_cache_write_failure_does_not_raise(self, tmp_path, monkeypatch):
        """A failing os.replace (e.g. read-only dir) → build still succeeds, no exception."""
        _patch_cache_dir(monkeypatch, tmp_path)
        d = tmp_path / "dict.txt"
        _make_dict(d, [("france", 100)])

        def _failing_replace(src, dst):
            raise OSError("simulated read-only cache dir")

        monkeypatch.setattr(
            "resolvekit.shared.sources.symspell_base.os.replace", _failing_replace
        )

        source = _make_source(d)
        source.warm()  # Must not raise

        assert source._sym_spell is not None, (
            "Build must succeed even when cache write fails"
        )
        # No file file should exist (the temp file might linger but the target won't).
        cache_dir = tmp_path / "cache"
        compiled_dir = cache_dir / "compiled"
        files = (
            list(compiled_dir.glob("symspell-test_ss-*.bin"))
            if compiled_dir.exists()
            else []
        )
        assert len(files) == 0, (
            f"No cache file should exist after a failed save: {files}"
        )

    def test_non_oserror_save_failure_keeps_built_index(self, tmp_path, monkeypatch):
        """A non-OSError from serializing the index must not escape.

        If it escaped _do_build(), _ensure_built() would mark the build failed
        and discard the successfully built in-memory index for the process.
        """
        _patch_cache_dir(monkeypatch, tmp_path)
        d = tmp_path / "dict.txt"
        _make_dict(d, [("france", 100)])

        def _failing_save(self):
            raise ValueError("simulated failure")

        monkeypatch.setattr(SymSpellIndex, "to_bytes", _failing_save)

        source = _make_source(d)
        source.warm()  # Must not raise

        assert source._built is True, "Build must be marked successful"
        assert source._sym_spell is not None, (
            "In-memory index must survive a cache-save failure"
        )


class TestCompiledCacheTempEviction:
    def test_aged_temp_reaped_fresh_temp_kept(self, tmp_path, monkeypatch):
        """Eviction reaps leaked temp files past the age threshold only.

        A fresh temp file may belong to a concurrent writer mid-save and must
        survive; an hours-old one is a leak from a crashed writer.
        """
        import time as time_mod

        _patch_cache_dir(monkeypatch, tmp_path)
        d = tmp_path / "dict.txt"
        _make_dict(d, [("france", 100)])

        compiled_dir = tmp_path / "cache" / "compiled"
        compiled_dir.mkdir(parents=True)
        old_tmp = compiled_dir / "symspell-test_ss-deadbeef.tmp.999.aaaaaaaa"
        old_tmp.write_bytes(b"leaked")
        os.utime(old_tmp, (time_mod.time() - 7200, time_mod.time() - 7200))
        fresh_tmp = compiled_dir / "symspell-test_ss-deadbeef.tmp.999.bbbbbbbb"
        fresh_tmp.write_bytes(b"in-flight")

        source = _make_source(d)
        source.warm()  # save runs eviction

        assert not old_tmp.exists(), "Aged temp file must be reaped"
        assert fresh_tmp.exists(), "Fresh temp file must survive eviction"


class TestCompiledCacheIdempotent:
    def test_warm_is_idempotent(self, tmp_path, monkeypatch):
        """Calling warm() twice must not trigger a second build."""
        _patch_cache_dir(monkeypatch, tmp_path)
        d = tmp_path / "dict.txt"
        _make_dict(d, [("france", 100)])

        source = _make_source(d)
        source.warm()

        assert source._built is True
        first_instance = source._sym_spell

        # Track any invocation of _load_dictionary_from_path on the second call.
        load_calls: list[int] = []
        orig_load = source._load_dictionary_from_path

        def tracked_load(path):
            load_calls.append(1)
            return orig_load(path)

        source._load_dictionary_from_path = tracked_load  # type: ignore[method-assign]

        source.warm()  # Second call — must be a no-op.

        assert source._built is True
        assert source._sym_spell is first_instance, (
            "Second warm() must not rebuild the index"
        )
        assert len(load_calls) == 0, (
            "Text load must not be invoked on the second warm() call"
        )


def test_compiled_cache_uses_content_not_file_location_or_timestamps(
    tmp_path, monkeypatch
):
    _patch_cache_dir(monkeypatch, tmp_path)
    original = tmp_path / "dict.txt"
    relocated = tmp_path / "relocated.txt"
    _make_dict(original, [("france", 100)])
    relocated.write_bytes(original.read_bytes())
    first = _make_source(original)
    first.warm()

    peer = _make_source(relocated)
    with monkeypatch.context() as patch:

        def fail_if_text_loaded(*_args):
            raise AssertionError("identical bytes should reuse the existing cache")

        patch.setattr(peer, "_load_dictionary_from_path", fail_if_text_loaded)
        peer.warm()

    stamp = original.stat()
    _make_dict(original, [("greece", 100)])
    os.utime(original, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert original.stat().st_size == stamp.st_size
    source = _make_source(original)
    source.warm()
    assert source._sym_spell is not None
    assert "greece" in source._sym_spell.words
    assert "france" not in source._sym_spell.words


def test_verified_dictionary_ignores_cache_without_trusted_derivation(
    tmp_path, monkeypatch
):
    from resolvekit.core.datapack import ArtifactFile

    _patch_cache_dir(monkeypatch, tmp_path)
    dictionary = tmp_path / "dict.txt"
    _make_dict(dictionary, [("france", 100)])
    file = ArtifactFile.observe(dictionary)
    source = _make_source(dictionary)
    source._observed_dicts[str(dictionary)] = file
    cache = source._cache_path(source._compiled_cache_key([file]))
    cache.parent.mkdir(parents=True)
    unrelated = SymSpellIndex()
    unrelated.load({"greece": 100})
    cache.write_bytes(unrelated.to_bytes())

    source.warm()
    assert "france" in source._sym_spell.words
    assert "greece" not in source._sym_spell.words

    peer = _make_source(dictionary)
    peer._observed_dicts[str(dictionary)] = file

    def fail_if_text_loaded(*_args):
        raise AssertionError("the attested cache should be reused")

    monkeypatch.setattr(peer, "_load_dictionary_from_path", fail_if_text_loaded)
    peer.warm()
    assert "france" in peer._sym_spell.words


def test_verified_derivation_reused_by_a_fresh_process(tmp_path, monkeypatch):
    from resolvekit.core.datapack import ArtifactFile

    cache_dir = _patch_cache_dir(monkeypatch, tmp_path)
    dictionary = tmp_path / "dict.txt"
    _make_dict(dictionary, [("france", 100)])
    source = _make_source(dictionary)
    source._observed_dicts[str(dictionary)] = ArtifactFile.observe(dictionary)
    source.warm()

    script = """
import sys
from pathlib import Path
from resolvekit.core.datapack import ArtifactFile
from resolvekit.shared.sources import _symspell_cache, symspell_base

dictionary, cache, key = map(Path, sys.argv[1:])
_symspell_cache._key_path = lambda: key
symspell_base.get_cache_dir = lambda: cache
source = symspell_base.SymSpellSource(
    "test_ss", "x", str(dictionary), use_compiled_cache=True
)
source._observed_dicts[str(dictionary)] = ArtifactFile.observe(dictionary)

def fail_if_text_loaded(*_args):
    raise AssertionError("fresh process unexpectedly rebuilt the dictionary")

source._load_dictionary_from_path = fail_if_text_loaded
assert source.spelling_suggestions("frannce")[0].term == "france"
"""
    subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(dictionary),
            str(cache_dir),
            str(tmp_path / "local-state" / "cache-key"),
        ],
        check=True,
        timeout=30,
    )


def test_concurrent_builders_create_one_local_key(tmp_path, monkeypatch):
    from resolvekit.shared.sources._symspell_cache import _authentication_key

    _patch_cache_dir(monkeypatch, tmp_path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        keys = tuple(pool.map(lambda _: _authentication_key(create=True), range(16)))
    assert keys[0] is not None
    assert all(key == keys[0] for key in keys)


@pytest.mark.parametrize("change", ["payload", "recipe", "key", "origin"])
def test_verified_cache_mismatch_never_reaches_the_loader(
    change, tmp_path, monkeypatch
):
    from resolvekit.core.datapack import ArtifactFile

    cache_dir = _patch_cache_dir(monkeypatch, tmp_path)
    dictionary = tmp_path / "dict.txt"
    _make_dict(dictionary, [("france", 100)])
    source = _make_source(dictionary)
    if change != "origin":
        source._observed_dicts[str(dictionary)] = ArtifactFile.observe(dictionary)
    source.warm()
    cache = next(cache_dir.glob("compiled/*.bin"))
    if change == "key":
        (tmp_path / "local-state" / "cache-key").unlink()
    elif change == "payload":
        payload = bytearray(cache.read_bytes())
        payload[-1] ^= 1
        cache.write_bytes(payload)
    elif change == "recipe":
        _make_dict(dictionary, [("greece", 100)])

    peer = _make_source(dictionary)
    file = ArtifactFile.observe(dictionary)
    peer._observed_dicts[str(dictionary)] = file
    if change in {"recipe", "origin"}:
        path = peer._cache_path(peer._compiled_cache_key([file]))
        path.write_bytes(cache.read_bytes())

    events = []
    load_text, load_bytes = peer._load_dictionary_from_path, SymSpellIndex.load_bytes

    def record_text(path, words):
        events.append("text")
        load_text(path, words)

    def record_bytes(index, payload):
        events.append("bytes")
        load_bytes(index, payload)

    monkeypatch.setattr(peer, "_load_dictionary_from_path", record_text)
    monkeypatch.setattr(SymSpellIndex, "load_bytes", record_bytes)
    peer.warm()
    assert events[0] == "text"
    assert set(peer._sym_spell.words) == (
        {"greece"} if change == "recipe" else {"france"}
    )


def test_verified_dictionary_preserves_failed_lazy_build_evidence(
    tmp_path, monkeypatch
):
    from resolvekit.core.datapack import ArtifactFile

    dictionary = tmp_path / "dict.txt"
    _make_dict(dictionary, [("france", 100)])
    source = _make_source(dictionary, use_compiled_cache=False)
    file = ArtifactFile.observe(dictionary)
    source._observed_dicts[str(dictionary)] = file

    def fail_build(*_args):
        raise ValueError("could not read dictionary")

    monkeypatch.setattr(source, "_load_dictionary_from_path", fail_build)
    with pytest.raises(ValueError, match="could not read"):
        source.warm()
    file.assert_unchanged()
    with pytest.raises(ValueError, match="use could not be verified"):
        file.assert_attested()


@pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes")
def test_configured_key_directory_replaces_an_unusable_home(
    tmp_path, monkeypatch, caplog
):
    from resolvekit.shared.sources._symspell_cache import _warn_cache_disabled

    home, cache_dir = tmp_path / "home", tmp_path / "cache"
    home.mkdir()
    home.chmod(0o777)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        "resolvekit.shared.sources.symspell_base.get_cache_dir", lambda: cache_dir
    )
    dictionary = tmp_path / "dict.txt"
    _make_dict(dictionary, [("france", 100)])

    _warn_cache_disabled.cache_clear()
    for _ in range(2):
        _make_source(dictionary).warm()
    assert not list(cache_dir.glob("compiled/*.bin"))
    assert caplog.text.count("RESOLVEKIT_KEY_DIR") == 1

    # The parent is as open as /tmp. Only the key directory has to be private.
    monkeypatch.setenv("RESOLVEKIT_KEY_DIR", str(home / "keys"))
    _make_source(dictionary).warm()
    assert len(list(cache_dir.glob("compiled/*.bin"))) == 1
    assert (home / "keys").stat().st_mode & 0o077 == 0
    _warn_cache_disabled.cache_clear()


class _Store:
    """A store with fixed names that counts how often they are read."""

    _rows_are_fixed = True

    def __init__(self, *names, digest="d1"):
        self._names = names
        self._snapshot = SimpleNamespace(digest=digest)
        self.scans = 0

    def iter_names(self):
        self.scans += 1
        yield from ((name, "x/1") for name in self._names)


def _may_find(source, text, store, deadline=None) -> bool:
    return source._gap.may_have_near(
        text, store, source, max_distance=2, deadline=deadline
    )


def test_missing_names_are_kept_for_the_next_process(tmp_path, monkeypatch):
    cache_dir = _patch_cache_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(_name_gap, "_QUICK_CHECK_WORDS", 0)
    monkeypatch.setattr(_name_gap, "_CHECK_AFTER_COMPOUNDS", 0)
    dictionary = tmp_path / "dict.txt"
    _make_dict(dictionary, [("france", 100), ("kenya", 3)])
    names = ["france", "costa rica"]

    first, store = _make_source(dictionary), _Store(*names)
    first.warm()
    assert _may_find(first, "cost rica", store)
    assert not _may_find(first, "zzz qqqq", store)
    assert store.scans == 1

    # A query with a deadline may use the answer, even for a large store.
    peer, same = _make_source(dictionary), _Store(*names)
    peer.warm()
    assert not _may_find(peer, "zzz qqqq", same, deadline=1.0)
    assert _may_find(peer, "cost rica", same, deadline=1.0)
    assert same.scans == 0

    # Other names and another dictionary each need a new check.
    assert _may_find(peer, "zzz qqqq", _Store("peru", digest="d2"), deadline=1.0)
    extra = tmp_path / "extra.txt"
    _make_dict(extra, [("chad", 1)])
    peer.load_additional_dictionary(str(extra))
    assert _may_find(peer, "zzz qqqq", _Store(*names), deadline=1.0)

    # So does a file that someone else has changed.
    [record] = cache_dir.glob("compiled/*-gap-*")
    record.write_bytes(record.read_bytes().replace(b"costa rica", b"costa ricx"))
    tampered = _make_source(dictionary)
    tampered.warm()
    assert _may_find(tampered, "zzz qqqq", _Store(*names), deadline=1.0)


def test_missing_names_with_a_later_dictionary_are_not_kept(tmp_path, monkeypatch):
    cache_dir = _patch_cache_dir(monkeypatch, tmp_path)
    monkeypatch.setattr(_name_gap, "_QUICK_CHECK_WORDS", 0)
    monkeypatch.setattr(_name_gap, "_CHECK_AFTER_COMPOUNDS", 0)
    dictionary, extra = tmp_path / "dict.txt", tmp_path / "extra.txt"
    _make_dict(dictionary, [("france", 100)])
    _make_dict(extra, [("peru", 1)])
    source, borrower = _make_source(dictionary), _make_source(dictionary)
    borrower.share_symspell_from(source)
    borrower.warm()
    borrower.load_additional_dictionary(str(extra))

    assert not _may_find(source, "zzz qqqq", _Store("france", "peru"))
    assert not list(cache_dir.glob("compiled/*-gap-*"))
