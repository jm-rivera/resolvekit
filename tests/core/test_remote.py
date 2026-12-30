"""Tests for remote data pack download infrastructure."""

from __future__ import annotations

import ftplib
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from pathlib import Path
from unittest.mock import patch

import pooch
import pytest
import requests

from resolvekit._core import remote
from resolvekit._core.config import (
    _reset_config,
    configure,
    get_auto_download,
    get_offline,
)
from resolvekit._core.datapack import (
    NORMALIZER_VERSION,
    DataPackLoader,
    DataPackMetadata,
    RemoteArtifactSpec,
)
from resolvekit._core.remote import (
    _make_fetcher,
    _module_cache_dir,
    clear_module_cache,
    download_module_data,
    ensure_datapack_ready,
    is_cached,
)
from resolvekit.errors import (
    DataPackNotAvailableError,
    DownloadError,
    EnvironmentVariableError,
)


@pytest.fixture()
def remote_metadata(tmp_path: Path) -> DataPackMetadata:
    """Create a remote metadata instance with one sqlite artifact."""
    sqlite_content = b"fake sqlite content for testing"
    sqlite_sha256 = hashlib.sha256(sqlite_content).hexdigest()
    gz_content = gzip.compress(sqlite_content)
    gz_sha256 = hashlib.sha256(gz_content).hexdigest()

    return DataPackMetadata(
        datapack_id="geo.cities-v2026.1",
        module_id="geo.cities",
        domain_pack_id="geo",
        entity_schema_version="1.0",
        feature_schema_version="geo.features.v1",
        build_timestamp="2026-01-01T00:00:00Z",
        distribution="remote",
        remote_artifacts={
            "sqlite": RemoteArtifactSpec(
                url="https://github.com/jm-rivera/resolvekit/releases/download/data-v2026.1/geo-cities-entities.sqlite.gz",
                sha256=sqlite_sha256,
                gz_sha256=gz_sha256,
                size_mb=117.0,
            ),
        },
    )


@pytest.fixture()
def remote_metadata_multi(tmp_path: Path) -> DataPackMetadata:
    """Create a remote metadata instance with sqlite + symspell artifacts."""
    sqlite_content = b"fake sqlite content for testing"
    sqlite_sha256 = hashlib.sha256(sqlite_content).hexdigest()
    sqlite_gz_sha256 = hashlib.sha256(gzip.compress(sqlite_content)).hexdigest()

    symspell_content = b"fake symspell dictionary bytes"
    symspell_sha256 = hashlib.sha256(symspell_content).hexdigest()
    symspell_gz_sha256 = hashlib.sha256(gzip.compress(symspell_content)).hexdigest()

    return DataPackMetadata(
        datapack_id="geo.cities-v2026.1",
        module_id="geo.cities",
        domain_pack_id="geo",
        entity_schema_version="1.0",
        feature_schema_version="geo.features.v1",
        build_timestamp="2026-01-01T00:00:00Z",
        distribution="remote",
        artifacts={"symspell": "symspell.dict"},
        remote_artifacts={
            "sqlite": RemoteArtifactSpec(
                url="https://example.com/data-v2026.1/geo-cities-entities.sqlite.gz",
                sha256=sqlite_sha256,
                gz_sha256=sqlite_gz_sha256,
                size_mb=117.0,
            ),
            "symspell": RemoteArtifactSpec(
                url="https://example.com/data-v2026.1/geo-cities-symspell.dict.gz",
                sha256=symspell_sha256,
                gz_sha256=symspell_gz_sha256,
                size_mb=2.6,
            ),
        },
    )


@pytest.fixture()
def bundled_metadata() -> DataPackMetadata:
    return DataPackMetadata(
        datapack_id="geo.countries-v2026.1",
        module_id="geo.countries",
        domain_pack_id="geo",
        entity_schema_version="1.0",
        feature_schema_version="geo.features.v1",
        build_timestamp="2026-01-01T00:00:00Z",
        distribution="bundled",
    )


@pytest.fixture()
def package_dir(tmp_path: Path, remote_metadata: DataPackMetadata) -> Path:
    """Create a mock package datapack dir with metadata.json."""
    pkg = tmp_path / "package_datapack"
    pkg.mkdir()
    remote_metadata.to_file(pkg / "metadata.json")
    return pkg


@pytest.fixture(autouse=True)
def _reset_config_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    """Reset config and use tmp_path as cache dir for all tests."""
    _reset_config()
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("RESOLVEKIT_AUTO_DOWNLOAD", raising=False)
    monkeypatch.delenv("RESOLVEKIT_OFFLINE", raising=False)
    remote._verified_digests.clear()
    yield
    _reset_config()
    remote._verified_digests.clear()


class TestEnsureDatapackReady:
    def test_bundled_returns_package_dir(
        self, bundled_metadata: DataPackMetadata, tmp_path: Path
    ) -> None:
        pkg_dir = tmp_path / "pkg"
        pkg_dir.mkdir()
        result = ensure_datapack_ready(bundled_metadata, pkg_dir)
        assert result == pkg_dir

    def test_remote_not_cached_auto_download_disabled_raises(
        self,
        remote_metadata: DataPackMetadata,
        package_dir: Path,
    ) -> None:
        with pytest.raises(DataPackNotAvailableError) as exc_info:
            ensure_datapack_ready(remote_metadata, package_dir)
        assert "geo.cities" in str(exc_info.value)
        assert "resolvekit.download" in str(exc_info.value)

    def test_remote_cached_returns_cache_dir(
        self,
        remote_metadata: DataPackMetadata,
        package_dir: Path,
    ) -> None:
        # Pre-populate cache with correct hash
        cache_dir = _module_cache_dir(remote_metadata.module_id)
        cache_dir.mkdir(parents=True)
        sqlite_content = b"fake sqlite content for testing"
        (cache_dir / "entities.sqlite").write_bytes(sqlite_content)

        result = ensure_datapack_ready(remote_metadata, package_dir)
        assert result == cache_dir

    def test_remote_auto_download_calls_download(
        self,
        remote_metadata: DataPackMetadata,
        package_dir: Path,
    ) -> None:
        configure(auto_download=True)
        with patch("resolvekit._core.remote.download_module_data") as mock_download:
            cache = _module_cache_dir(remote_metadata.module_id)
            mock_download.return_value = cache
            result = ensure_datapack_ready(remote_metadata, package_dir)
            mock_download.assert_called_once_with(remote_metadata)
            assert result == cache

    def test_offline_mode_raises(
        self,
        remote_metadata: DataPackMetadata,
        package_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
        with pytest.raises(DataPackNotAvailableError):
            ensure_datapack_ready(remote_metadata, package_dir)


_ON = ["1", "true", "YES", "On", " 1 "]
_OFF = ["0", "False", "no", "OFF"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [*((value, True) for value in _ON), *((value, False) for value in _OFF)],
)
def test_environment_switches(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: bool
) -> None:
    configure(auto_download=None)
    monkeypatch.setenv("RESOLVEKIT_AUTO_DOWNLOAD", value)
    monkeypatch.setenv("RESOLVEKIT_OFFLINE", value)
    assert get_auto_download() is expected
    configure(auto_download=not expected)
    assert get_auto_download() is not expected
    assert get_offline() is expected


@pytest.mark.parametrize("read", [get_auto_download, get_offline])
def test_an_unknown_environment_switch_is_refused(
    monkeypatch: pytest.MonkeyPatch, read: Callable[[], bool]
) -> None:
    variable = (
        "RESOLVEKIT_OFFLINE" if read is get_offline else "RESOLVEKIT_AUTO_DOWNLOAD"
    )
    configure(auto_download=None)
    monkeypatch.setenv(variable, "")
    assert read() is False
    monkeypatch.setenv(variable, "maybe")
    with pytest.raises(EnvironmentVariableError) as caught:
        read()
    assert isinstance(caught.value, ValueError)
    assert caught.value.variable == variable
    assert {"1", "true", "yes", "on", "0", "false", "no", "off"} == set(
        caught.value.accepted
    )


class TestIsCached:
    def test_remote_not_cached(self, remote_metadata: DataPackMetadata) -> None:
        assert is_cached(remote_metadata) is False

    def test_remote_cached_correct_hash(
        self, remote_metadata: DataPackMetadata
    ) -> None:
        cache_dir = _module_cache_dir(remote_metadata.module_id)
        cache_dir.mkdir(parents=True)
        (cache_dir / "entities.sqlite").write_bytes(b"fake sqlite content for testing")
        assert is_cached(remote_metadata) is True

    def test_remote_cached_wrong_hash(self, remote_metadata: DataPackMetadata) -> None:
        cache_dir = _module_cache_dir(remote_metadata.module_id)
        cache_dir.mkdir(parents=True)
        (cache_dir / "entities.sqlite").write_bytes(b"wrong content")
        assert is_cached(remote_metadata) is False


class TestClearModuleCache:
    def test_clears_existing(self, remote_metadata: DataPackMetadata) -> None:
        cache_dir = _module_cache_dir(remote_metadata.module_id)
        cache_dir.mkdir(parents=True)
        (cache_dir / "entities.sqlite").write_bytes(b"data")
        clear_module_cache(remote_metadata.module_id)
        assert not cache_dir.exists()

    def test_noop_if_not_exists(self) -> None:
        clear_module_cache("nonexistent.module")


class TestDownloadModuleData:
    def test_offline_raises(
        self,
        remote_metadata: DataPackMetadata,
        package_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
        with pytest.raises(DataPackNotAvailableError):
            download_module_data(remote_metadata)

    @pytest.mark.parametrize("uppercase", [False, True])
    def test_copies_metadata_and_downloads_sqlite(
        self,
        remote_metadata: DataPackMetadata,
        package_dir: Path,
        uppercase: bool,
    ) -> None:
        """metadata.json is copied from the wheel. sqlite is fetched and renamed."""
        sqlite_content = b"fake sqlite content for testing"
        if uppercase:
            assert remote_metadata.remote_artifacts
            spec = remote_metadata.remote_artifacts["sqlite"]
            remote_metadata.remote_artifacts["sqlite"] = spec.model_copy(
                update={"sha256": spec.sha256.upper()}
            )

        def fake_fetch(
            fetcher: pooch.Pooch,
            fname: str,
            progressbar: bool = False,
            processor: object = None,
        ) -> str:
            cache_dir = fetcher.path
            decompressed_name = (
                fname.removesuffix(".gz") if fname.endswith(".gz") else fname
            )
            sqlite_path = cache_dir / decompressed_name
            sqlite_path.write_bytes(sqlite_content)
            return str(sqlite_path)

        with patch.object(pooch.Pooch, "fetch", fake_fetch):
            result = download_module_data(remote_metadata)

        assert (result / "metadata.json").exists()
        assert (result / "entities.sqlite").read_bytes() == sqlite_content
        assert is_cached(remote_metadata)

    def test_rejects_mismatched_decompressed_bytes(
        self, remote_metadata: DataPackMetadata, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def wrong_content(fetcher, fname, *, progressbar, processor):
            path = fetcher.path / "downloaded.sqlite"
            path.write_bytes(b"unexpected content")
            return str(path)

        monkeypatch.setattr(pooch.Pooch, "fetch", wrong_content)
        with pytest.raises(DownloadError) as caught:
            download_module_data(remote_metadata)
        assert caught.value.module_id == "geo.cities"
        assert caught.value.url == _sqlite_spec(remote_metadata).url
        assert isinstance(caught.value.__cause__, ValueError)
        assert not is_cached(remote_metadata)
        cache = _module_cache_dir(remote_metadata.module_id)
        assert not [path for path in cache.rglob("*") if path.is_file()]

    @pytest.mark.parametrize(
        "cause",
        [
            requests.ConnectionError("no route"),
            requests.HTTPError("404"),
            ValueError("SHA256 hash of downloaded file does not match"),
            EOFError("truncated archive"),
            ftplib.error_perm("530 Login incorrect"),
            requests.HTTPError("404 for url: https://me:sekret@mirror.example/data/"),
        ],
        ids=lambda cause: type(cause).__name__,
    )
    def test_failed_fetch_names_the_module_and_the_mirror(
        self,
        remote_metadata: DataPackMetadata,
        package_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
        cause: Exception,
    ) -> None:
        def fail(*args: object, **kwargs: object) -> str:
            raise cause

        monkeypatch.setattr(pooch.Pooch, "fetch", fail)
        monkeypatch.setenv(
            "RESOLVEKIT_RELEASE_BASE_URL", "https://me:sekret@mirror.example/data"
        )
        monkeypatch.setenv("RESOLVEKIT_AUTO_DOWNLOAD", "1")
        with pytest.raises(DownloadError) as caught:
            ensure_datapack_ready(remote_metadata, package_dir)
        assert caught.value.module_id == "geo.cities"
        assert (
            caught.value.url
            == "https://mirror.example/data/geo-cities-entities.sqlite.gz"
        )
        assert "sekret" not in str(caught.value)
        assert caught.value.__cause__ is cause

    def test_unusable_cache_directory_is_a_download_error(
        self, remote_metadata: DataPackMetadata, tmp_path: Path
    ) -> None:
        blocked = tmp_path / "file"
        blocked.touch()
        configure(cache_dir=blocked)
        with pytest.raises(DownloadError) as caught:
            download_module_data(remote_metadata)
        assert caught.value.module_id == "geo.cities"
        assert caught.value.url is None
        assert isinstance(caught.value.__cause__, OSError)

    def test_downloads_every_remote_artifact(
        self,
        remote_metadata_multi: DataPackMetadata,
        tmp_path: Path,
    ) -> None:
        """sqlite and symspell.dict are both fetched and renamed to local filenames."""
        pkg = tmp_path / "package_datapack"
        pkg.mkdir()
        remote_metadata_multi.to_file(pkg / "metadata.json")

        sqlite_content = b"fake sqlite content for testing"
        symspell_content = b"fake symspell dictionary bytes"
        payloads = {
            "geo-cities-entities.sqlite.gz": sqlite_content,
            "geo-cities-symspell.dict.gz": symspell_content,
        }

        def fake_fetch(
            fetcher: pooch.Pooch,
            fname: str,
            progressbar: bool = False,
            processor: object = None,
        ) -> str:
            cache_dir = fetcher.path
            decompressed_name = fname.removesuffix(".gz")
            out = cache_dir / decompressed_name
            out.write_bytes(payloads[fname])
            return str(out)

        with patch.object(pooch.Pooch, "fetch", fake_fetch):
            result = download_module_data(remote_metadata_multi)

        assert (result / "metadata.json").exists()
        assert (result / "entities.sqlite").read_bytes() == sqlite_content
        assert (result / "symspell.dict").read_bytes() == symspell_content
        # And the originally-named decompressed files were renamed away
        assert not (result / "geo-cities-entities.sqlite").exists()
        assert not (result / "geo-cities-symspell.dict").exists()

    def test_mid_download_failure_discards_stage(
        self,
        remote_metadata_multi: DataPackMetadata,
        tmp_path: Path,
    ) -> None:
        """A failure after the first artifact does not publish a generation."""
        pkg = tmp_path / "package_datapack"
        pkg.mkdir()
        remote_metadata_multi.to_file(pkg / "metadata.json")

        sqlite_content = b"fake sqlite content for testing"
        first_call = {"done": False}

        def flaky_fetch(
            fetcher: pooch.Pooch,
            fname: str,
            progressbar: bool = False,
            processor: object = None,
        ) -> str:
            cache_dir = fetcher.path
            if not first_call["done"]:
                first_call["done"] = True
                out = cache_dir / fname.removesuffix(".gz")
                out.write_bytes(sqlite_content)
                return str(out)
            raise RuntimeError("simulated mid-download failure")

        with (
            patch.object(pooch.Pooch, "fetch", flaky_fetch),
            pytest.raises(DownloadError) as caught,
        ):
            download_module_data(remote_metadata_multi)
        assert isinstance(caught.value.__cause__, RuntimeError)
        assert remote_metadata_multi.remote_artifacts
        assert (
            caught.value.url == remote_metadata_multi.remote_artifacts["symspell"].url
        )

        cache_dir = _module_cache_dir(remote_metadata_multi.module_id)
        assert not is_cached(remote_metadata_multi)
        assert not list(cache_dir.rglob(".stage-*"))
        assert not list(cache_dir.rglob("entities.sqlite"))

    def test_partial_cache_is_not_cached(
        self,
        remote_metadata_multi: DataPackMetadata,
    ) -> None:
        """is_cached returns False when sqlite is present and symspell.dict is missing."""
        cache_dir = _module_cache_dir(remote_metadata_multi.module_id)
        cache_dir.mkdir(parents=True)
        (cache_dir / "entities.sqlite").write_bytes(b"fake sqlite content for testing")
        assert is_cached(remote_metadata_multi) is False


class TestDataPackMetadataValidation:
    def test_remote_requires_remote_artifacts_sqlite(self) -> None:
        with pytest.raises(ValueError, match="remote_artifacts\\['sqlite'\\]"):
            DataPackMetadata(
                datapack_id="test",
                module_id="geo.cities",
                domain_pack_id="geo",
                entity_schema_version="1.0",
                feature_schema_version="geo.features.v1",
                build_timestamp="2026-01-01T00:00:00Z",
                distribution="remote",
            )

    def test_remote_artifact_keys_must_match_artifacts(self) -> None:
        """remote_artifacts may only contain 'sqlite' + keys declared in artifacts."""
        with pytest.raises(ValueError, match="undeclared artifacts"):
            DataPackMetadata(
                datapack_id="test",
                module_id="geo.cities",
                domain_pack_id="geo",
                entity_schema_version="1.0",
                feature_schema_version="geo.features.v1",
                build_timestamp="2026-01-01T00:00:00Z",
                distribution="remote",
                remote_artifacts={
                    "sqlite": RemoteArtifactSpec(
                        url="https://x", sha256="a", gz_sha256="b"
                    ),
                    "symspell": RemoteArtifactSpec(
                        url="https://x", sha256="a", gz_sha256="b"
                    ),
                },
            )

    def test_remote_missing_spec_for_declared_artifact(self) -> None:
        """Every key in artifacts must have a matching remote_artifacts spec."""
        with pytest.raises(ValueError, match="missing specs for declared artifacts"):
            DataPackMetadata(
                datapack_id="test",
                module_id="geo.cities",
                domain_pack_id="geo",
                entity_schema_version="1.0",
                feature_schema_version="geo.features.v1",
                build_timestamp="2026-01-01T00:00:00Z",
                distribution="remote",
                artifacts={"symspell": "symspell.dict"},
                remote_artifacts={
                    "sqlite": RemoteArtifactSpec(
                        url="https://x", sha256="a", gz_sha256="b"
                    ),
                },
            )

    def test_bundled_rejects_remote_artifacts(self) -> None:
        with pytest.raises(ValueError, match="bundled datapacks must not"):
            DataPackMetadata(
                datapack_id="test",
                module_id="geo.countries",
                domain_pack_id="geo",
                entity_schema_version="1.0",
                feature_schema_version="geo.features.v1",
                build_timestamp="2026-01-01T00:00:00Z",
                distribution="bundled",
                remote_artifacts={
                    "sqlite": RemoteArtifactSpec(
                        url="https://x", sha256="a", gz_sha256="b"
                    ),
                },
            )

    def test_bundled_no_remote_url_ok(self) -> None:
        meta = DataPackMetadata(
            datapack_id="test",
            module_id="geo.countries",
            domain_pack_id="geo",
            entity_schema_version="1.0",
            feature_schema_version="geo.features.v1",
            build_timestamp="2026-01-01T00:00:00Z",
            distribution="bundled",
        )
        assert meta.distribution == "bundled"
        assert meta.remote_url is None
        assert meta.download_size_mb is None


def _sqlite_spec(metadata: DataPackMetadata) -> RemoteArtifactSpec:
    assert metadata.remote_artifacts is not None
    return metadata.remote_artifacts["sqlite"]


class TestReleaseBaseUrlOverride:
    def test_make_fetcher_uses_env_override(
        self,
        remote_metadata: DataPackMetadata,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        custom_base = "https://my-mirror.example.com/releases/"
        monkeypatch.setenv("RESOLVEKIT_RELEASE_BASE_URL", custom_base)
        stage = _module_cache_dir(remote_metadata.module_id) / "stage"
        fetcher = _make_fetcher(_sqlite_spec(remote_metadata), path=stage)
        assert fetcher.base_url.startswith(custom_base)

    def test_make_fetcher_without_override_uses_metadata_url(
        self,
        remote_metadata: DataPackMetadata,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("RESOLVEKIT_RELEASE_BASE_URL", raising=False)
        spec = _sqlite_spec(remote_metadata)
        stage = _module_cache_dir(remote_metadata.module_id) / "stage"
        fetcher = _make_fetcher(spec, path=stage)
        assert fetcher.base_url in spec.url

    def test_make_fetcher_adds_trailing_slash_to_override(
        self,
        remote_metadata: DataPackMetadata,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(
            "RESOLVEKIT_RELEASE_BASE_URL",
            "https://my-mirror.example.com/releases",
        )
        stage = _module_cache_dir(remote_metadata.module_id) / "stage"
        fetcher = _make_fetcher(_sqlite_spec(remote_metadata), path=stage)
        assert fetcher.base_url.endswith("/")


class TestProgressbarFallback:
    """Pooch's progress bar needs tqdm, which resolvekit does not depend on.

    Downloads must work silently without it."""

    def test_progressbar_available_reflects_tqdm_presence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import importlib.util

        from resolvekit._core.remote import _progressbar_available

        real_find_spec = importlib.util.find_spec

        def fake_find_spec(name: str, *args: object, **kwargs: object) -> object:
            if name == "tqdm":
                return None
            return real_find_spec(name, *args, **kwargs)

        monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
        assert _progressbar_available() is False

    def test_fetch_runs_without_progressbar_when_tqdm_missing(
        self,
        remote_metadata: DataPackMetadata,
        package_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from resolvekit._core import remote

        monkeypatch.setattr(remote, "_progressbar_available", lambda: False)
        sqlite_content = b"fake sqlite content for testing"

        def fake_fetch(
            fetcher: pooch.Pooch,
            fname: str,
            progressbar: bool = False,
            processor: object = None,
        ) -> str:
            assert progressbar is False
            cache_dir = fetcher.path
            decompressed_name = (
                fname.removesuffix(".gz") if fname.endswith(".gz") else fname
            )
            sqlite_path = cache_dir / decompressed_name
            sqlite_path.write_bytes(sqlite_content)
            return str(sqlite_path)

        with patch.object(pooch.Pooch, "fetch", fake_fetch):
            result = download_module_data(remote_metadata)

        assert (result / "entities.sqlite").exists()


def test_corrupt_second_artifact_is_unavailable_offline(
    remote_metadata_multi: DataPackMetadata,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = _module_cache_dir(remote_metadata_multi.module_id)
    cache.mkdir(parents=True)
    (cache / "entities.sqlite").write_bytes(b"fake sqlite content for testing")
    (cache / "symspell.dict").write_bytes(b"corrupt")
    monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")

    assert not is_cached(remote_metadata_multi)
    with pytest.raises(DataPackNotAvailableError):
        ensure_datapack_ready(remote_metadata_multi, tmp_path)


def test_failed_publisher_leaves_verified_peer(
    remote_metadata_multi: DataPackMetadata,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread

    paused, winner_published = Event(), Event()

    def download_artifact(metadata, role, spec, stage):
        if role == "symspell" and current_thread().name == "failed_0":
            paused.set()
            assert winner_published.wait(5)
            raise RuntimeError("interrupted second download")
        payloads = {
            "sqlite": b"fake sqlite content for testing",
            "symspell": b"fake symspell dictionary bytes",
        }
        (stage / remote._local_filename(metadata, role)).write_bytes(payloads[role])

    monkeypatch.setattr(remote, "_download_one_artifact", download_artifact)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="failed") as workers:
        failed = workers.submit(download_module_data, remote_metadata_multi)
        try:
            assert paused.wait(5)
            assert not is_cached(remote_metadata_multi)
            published = download_module_data(remote_metadata_multi)
            assert is_cached(remote_metadata_multi)
        finally:
            winner_published.set()
        with pytest.raises(DownloadError):
            failed.result(timeout=5)

    assert ensure_datapack_ready(remote_metadata_multi, tmp_path) == published
    assert (published / "metadata.json").is_file()
    assert (published / "symspell.dict").is_file()


def test_fetcher_uses_selected_cache_root(
    remote_metadata: DataPackMetadata, tmp_path: Path
) -> None:
    root = tmp_path / "configured"
    configure(cache_dir=root)
    stage = _module_cache_dir(remote_metadata.module_id) / "stage"
    fetcher = _make_fetcher(_sqlite_spec(remote_metadata), path=stage)
    assert fetcher.path == stage
    assert fetcher.path.is_relative_to(root)


def test_successful_publishers_reuse_one_verified_generation(
    remote_metadata_multi: DataPackMetadata,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock

    from resolvekit._core.remote import cached_module_path

    root = tmp_path / "configured"
    configure(cache_dir=root)
    payloads = {
        "geo-cities-entities.sqlite.gz": b"fake sqlite content for testing",
        "geo-cities-symspell.dict.gz": b"fake symspell dictionary bytes",
    }
    second_asset = Barrier(2)
    lock = Lock()
    fetch_paths: list[Path] = []

    def fake_fetch(fetcher, fname, *, progressbar, processor):
        with lock:
            fetch_paths.append(fetcher.path)
        if "symspell" in fname:
            second_asset.wait(timeout=5)
        result = fetcher.path / fname.removesuffix(".gz")
        result.write_bytes(payloads[fname])
        return str(result)

    monkeypatch.setattr(pooch.Pooch, "fetch", fake_fetch)
    with ThreadPoolExecutor(max_workers=2) as writers:
        first = writers.submit(download_module_data, remote_metadata_multi)
        second = writers.submit(download_module_data, remote_metadata_multi)
        output = first.result(timeout=10)
        assert second.result(timeout=10) == output

    assert cached_module_path(remote_metadata_multi) == output
    assert len(set(fetch_paths)) == 4
    assert all(path.is_relative_to(root) for path in fetch_paths)
    assert all(not path.exists() for path in fetch_paths)
    cache = _module_cache_dir(remote_metadata_multi.module_id)
    assert list(cache.rglob("entities.sqlite")) == [output / "entities.sqlite"]


def test_corrupt_refresh_and_repair_preserve_active_reader(
    remote_metadata_multi: DataPackMetadata,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlite3
    from contextlib import closing

    from resolvekit import Resolver
    from resolvekit._core.store.sqlite_helpers import ensure_sqlite_schema

    entity_id = "fixture/1"
    db = tmp_path / "fixture.sqlite"
    ensure_sqlite_schema(db)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executemany(
            "INSERT INTO entities(entity_id,entity_type,canonical_name,canonical_name_norm)"
            " VALUES (?, 'geo.city', ?, ?)",
            [(entity_id, "Fixture", "fixture"), ("fixture/2", "Second", "second")],
        )
    db_bytes = db.read_bytes()
    dict_bytes = b"fixture 1\n"
    assert remote_metadata_multi.remote_artifacts
    metadata = remote_metadata_multi.model_copy(
        update={
            "module_id": "geo.download_fixture",
            "normalizer_version": NORMALIZER_VERSION,
            "store_file": "db/data.sqlite",
            "artifacts": {"symspell": "dict/names.txt"},
            "remote_artifacts": {
                role: spec.model_copy(
                    update={"sha256": hashlib.sha256(payload).hexdigest()}
                )
                for (role, spec), payload in zip(
                    remote_metadata_multi.remote_artifacts.items(),
                    (db_bytes, dict_bytes),
                    strict=True,
                )
            },
        }
    )
    package_path = tmp_path / "package"
    package_path.mkdir()
    metadata.to_file(package_path / "metadata.json")

    corrupt_download = False

    def fake_fetch(fetcher, fname, *, progressbar, processor):
        output = fetcher.path / fname.removesuffix(".gz")
        if "symspell" in fname:
            payload = b"corrupt dictionary" if corrupt_download else dict_bytes
        else:
            payload = db_bytes
        output.write_bytes(payload)
        return str(output)

    monkeypatch.setattr(pooch.Pooch, "fetch", fake_fetch)
    first = download_module_data(metadata)
    with Resolver.from_datapacks(datapack_paths=[package_path], warm=False) as reader:
        # Even with a healthy live generation, verify the bytes in the stage.
        corrupt_download = True
        with pytest.raises(DownloadError) as caught:
            download_module_data(metadata, force=True)
        assert caught.value.url.endswith("geo-cities-symspell.dict.gz")
        assert ensure_datapack_ready(metadata, package_path) == first
        assert reader.entity(entity_id).name == "Fixture"

        # Damage the cached auxiliary file and repair without replacing its path.
        (first / "dict/names.txt").write_bytes(b"corrupt cached dictionary")
        monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
        with pytest.raises(DataPackNotAvailableError):
            Resolver.from_datapacks(datapack_paths=[package_path], warm=False)
        monkeypatch.delenv("RESOLVEKIT_OFFLINE")
        configure(auto_download=True)
        corrupt_download = False
        with Resolver.from_datapacks(
            datapack_paths=[package_path], warm=False
        ) as repaired:
            repaired_path = ensure_datapack_ready(metadata, package_path)
            assert repaired.entity(entity_id).name == "Fixture"
        assert repaired_path != first
        assert (first / "dict/names.txt").read_bytes() == b"corrupt cached dictionary"
        assert (first / "db/data.sqlite").read_bytes() == db_bytes
        assert reader.entity("fixture/2").name == "Second"

    # The published descriptor locates the actual files with an unrelated cache root.
    configure(cache_dir=tmp_path / "other-cache")
    monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
    with Resolver.from_datapacks(datapack_paths=[repaired_path], warm=False) as offline:
        assert offline.entity(entity_id).name == "Fixture"


def test_recheck_legacy_sidecar_once(remote_metadata: DataPackMetadata) -> None:
    assert remote_metadata.remote_artifacts
    expected = remote_metadata.remote_artifacts["sqlite"].sha256
    folder = _module_cache_dir(remote_metadata.module_id)
    folder.mkdir(parents=True)
    asset = folder / "entities.sqlite"
    for content, valid in [
        (b"wrong", False),
        (b"fake sqlite content for testing", True),
    ]:
        asset.write_bytes(content)
        stat = asset.stat()
        (folder / "entities.sqlite.sha256").write_text(
            json.dumps(
                {"hash": expected, "size": stat.st_size, "mtime": stat.st_mtime}
            ),
            encoding="utf-8",
        )
        assert is_cached(remote_metadata) is valid
    with patch("resolvekit._core.remote._chunked_sha256") as rehash:
        assert is_cached(remote_metadata)
        rehash.assert_not_called()


def test_corrupt_remote_dictionary_triggers_cache_repair(
    remote_metadata_multi: DataPackMetadata, tmp_path: Path
) -> None:
    folder = _module_cache_dir(remote_metadata_multi.module_id)
    folder.mkdir(parents=True)
    (folder / "entities.sqlite").write_bytes(b"fake sqlite content for testing")
    (folder / "symspell.dict").write_bytes(b"corrupted")
    assert not is_cached(remote_metadata_multi)
    configure(auto_download=True)
    with patch("resolvekit._core.remote.download_module_data") as download:
        ensure_datapack_ready(remote_metadata_multi, tmp_path)
        download.assert_called_once_with(remote_metadata_multi)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root ignores directory permissions",
)
def test_read_only_cache_hashes_each_artifact_once(
    remote_metadata_multi: DataPackMetadata, tmp_path: Path
) -> None:
    """With no writable sidecars, listing and loading reuse one verification."""
    metadata = remote_metadata_multi.model_copy(
        update={"normalizer_version": NORMALIZER_VERSION}
    )
    package = tmp_path / "package_datapack"
    package.mkdir()
    metadata.to_file(package / "metadata.json")
    folder = _module_cache_dir(metadata.module_id)
    folder.mkdir(parents=True)
    (folder / "entities.sqlite").write_bytes(b"fake sqlite content for testing")
    (folder / "symspell.dict").write_bytes(b"fake symspell dictionary bytes")
    folder.chmod(0o555)
    try:
        with patch(
            "resolvekit._core.remote._chunked_sha256", wraps=remote._chunked_sha256
        ) as rehash:
            assert is_cached(metadata)
            assert is_cached(metadata)
            loaded = DataPackLoader().load(package)
        assert loaded.base_path == folder
        assert rehash.call_count == 2
        assert not list(folder.glob("*.sha256"))
    finally:
        folder.chmod(0o755)


def test_replaced_artifact_is_rehashed_after_memo(
    remote_metadata: DataPackMetadata,
) -> None:
    folder = _module_cache_dir(remote_metadata.module_id)
    folder.mkdir(parents=True)
    asset = folder / "entities.sqlite"
    good = b"fake sqlite content for testing"
    asset.write_bytes(good)
    assert is_cached(remote_metadata)
    later = asset.stat().st_mtime_ns + 1_000_000_000
    # Same size, new bytes: only the stat key tells the files apart.
    asset.write_bytes(b"x" * len(good))
    os.utime(asset, ns=(later, later))
    assert not is_cached(remote_metadata)
    asset.unlink()
    asset.write_bytes(good)
    assert is_cached(remote_metadata)


def test_published_generation_is_hashed_once_and_force_checks_it_again(
    remote_metadata: DataPackMetadata, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = b"fake sqlite content for testing"

    def fake_fetch(fetcher, fname, *, progressbar, processor):
        path = fetcher.path / fname.removesuffix(".gz")
        path.write_bytes(good)
        return str(path)

    monkeypatch.setattr(pooch.Pooch, "fetch", fake_fetch)
    first = download_module_data(remote_metadata)
    # A later process has only the sidecar to go on.
    remote._verified_digests.clear()
    with patch("resolvekit._core.remote._chunked_sha256") as rehash:
        assert is_cached(remote_metadata)
        rehash.assert_not_called()

    # Damage that keeps the size and mtime is invisible to the sidecar.
    asset = first / "entities.sqlite"
    stat = asset.stat()
    asset.write_bytes(b"x" * len(good))
    os.utime(asset, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    repaired = download_module_data(remote_metadata, force=True)
    assert repaired != first
    assert (repaired / "entities.sqlite").read_bytes() == good


@pytest.fixture()
def fake_downloads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Serve the fixture payloads without a network and record each fetch."""
    fetched: list[str] = []

    def fake_fetch(fetcher, fname, *, progressbar, processor):
        fetched.append(fname)
        path = fetcher.path / fname.removesuffix(".gz")
        path.write_bytes(
            b"fake symspell dictionary bytes"
            if "symspell" in fname
            else b"fake sqlite content for testing"
        )
        if processor is None:
            path.chmod(0o600)  # As pooch leaves a file it does not decompress.
        return str(path)

    monkeypatch.setattr(pooch.Pooch, "fetch", fake_fetch)
    return fetched


def _with_specs(metadata: DataPackMetadata, **update: object) -> DataPackMetadata:
    assert metadata.remote_artifacts
    specs = {
        role: spec.model_copy(update=update)
        for role, spec in metadata.remote_artifacts.items()
    }
    return metadata.model_copy(update={"remote_artifacts": specs})


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
@pytest.mark.parametrize(
    ("umask", "directory_mode", "file_mode"),
    [(0o022, 0o755, 0o644), (0o027, 0o750, 0o640)],
)
@pytest.mark.parametrize("suffix", [".gz", ""])
def test_published_files_follow_the_umask(
    remote_metadata: DataPackMetadata,
    fake_downloads: list[str],
    umask: int,
    directory_mode: int,
    file_mode: int,
    suffix: str,
) -> None:
    metadata = _with_specs(
        remote_metadata, url=f"https://example.org/entities.sqlite{suffix}"
    )
    previous = os.umask(umask)
    try:
        published = download_module_data(metadata)
    finally:
        os.umask(previous)
    cache = _module_cache_dir(metadata.module_id)
    for path in (cache, *cache.rglob("*")):
        expected = directory_mode if path.is_dir() else file_mode
        assert path.stat().st_mode & 0o777 == expected, path
    assert (published / "entities.sqlite").is_file()


def test_metadata_only_release_reuses_cached_files(
    remote_metadata_multi: DataPackMetadata, fake_downloads: list[str]
) -> None:
    published = download_module_data(remote_metadata_multi)
    fake_downloads.clear()
    moved = _with_specs(
        remote_metadata_multi,
        url="https://example.com/data-v2027.1/renamed.gz",
        gz_sha256="0" * 64,
        size_mb=1.0,
    )
    for metadata in (
        moved,
        remote_metadata_multi.model_copy(
            update={
                "description": "edited",
                "data_version": "2027.1",
                "build_timestamp": "2027-01-01T00:00:00Z",
                "quality_metrics": {"entity_count": 1},
            }
        ),
    ):
        assert remote.cached_module_path(metadata) == published
        assert download_module_data(metadata) == published
    assert not fake_downloads


def test_changed_files_are_not_served_from_the_cache(
    remote_metadata_multi: DataPackMetadata, fake_downloads: list[str]
) -> None:
    published = download_module_data(remote_metadata_multi)
    assert not is_cached(_with_specs(remote_metadata_multi, sha256="0" * 64))
    assert not is_cached(
        remote_metadata_multi.model_copy(update={"store_file": "other.sqlite"})
    )
    # Metadata that describes other files would misdirect a load by path.
    remote_metadata_multi.model_copy(update={"store_file": "other.sqlite"}).to_file(
        published / "metadata.json"
    )
    assert not is_cached(remote_metadata_multi)


@pytest.mark.parametrize("layout", ["generations", "flat"])
def test_error_says_when_the_cache_holds_another_release(
    remote_metadata: DataPackMetadata,
    fake_downloads: list[str],
    tmp_path: Path,
    layout: str,
) -> None:
    package = tmp_path / "package"
    with pytest.raises(DataPackNotAvailableError) as nothing_cached:
        ensure_datapack_ready(remote_metadata, package)
    assert nothing_cached.value.other_release_module_ids == []

    published = download_module_data(remote_metadata)
    if layout == "flat":
        flat = _module_cache_dir(remote_metadata.module_id)
        for file in ("metadata.json", "entities.sqlite"):
            (published / file).rename(flat / file)
        shutil.rmtree(flat / "generations")
        published = flat
    assert ensure_datapack_ready(remote_metadata, package) == published
    with pytest.raises(DataPackNotAvailableError) as other_release:
        ensure_datapack_ready(_with_specs(remote_metadata, sha256="0" * 64), package)
    assert other_release.value.module_ids == ["geo.cities"]
    assert other_release.value.other_release_module_ids == ["geo.cities"]

    # Damaged data of the current release belongs to no other release.
    (published / "entities.sqlite").write_bytes(b"corrupt")
    with pytest.raises(DataPackNotAvailableError) as damaged:
        ensure_datapack_ready(remote_metadata, package)
    assert damaged.value.other_release_module_ids == []

    # Metadata of a later version, with a field that this one does not know.
    later = remote_metadata.model_dump() | {
        "later": True,
        "min_resolvekit_version": "999.0",
    }
    (published / "metadata.json").write_text(json.dumps(later))
    with pytest.raises(DataPackNotAvailableError) as unreadable:
        ensure_datapack_ready(remote_metadata, package)
    assert unreadable.value.other_release_module_ids == []


@pytest.mark.parametrize(
    "changes",
    [
        {"later": True, "min_resolvekit_version": "999.0"},
        {"min_resolvekit_version": "999.0"},
        {"entity_schema_version": "2.0"},
    ],
)
def test_a_cached_copy_from_a_later_version_is_not_served(
    remote_metadata: DataPackMetadata,
    fake_downloads: list[str],
    changes: dict[str, object],
) -> None:
    published = download_module_data(remote_metadata)
    later = remote_metadata.model_dump() | changes
    (published / "metadata.json").write_text(json.dumps(later))
    assert not is_cached(remote_metadata)


def test_published_path_opens_as_shipped_data_from_any_cache(
    remote_metadata: DataPackMetadata,
    fake_downloads: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from resolvekit._core import module_registry

    metadata = remote_metadata.model_copy(
        update={"normalizer_version": NORMALIZER_VERSION}
    )
    # tests/core runs with an empty manifest; list this module as it is shipped.
    entry = metadata.model_dump(include={"distribution", "remote_artifacts"})
    monkeypatch.setattr(
        module_registry,
        "iter_manifest_entries",
        lambda: iter([(metadata.module_id, tmp_path / "wheel", entry)]),
    )
    published = download_module_data(metadata)
    monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
    for cache in (tmp_path / "cache", tmp_path / "other-cache"):
        monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache))
        loaded = DataPackLoader().load(published)
        assert loaded.base_path == published
        assert loaded.is_shipped

    # Outside its own cache there is no second copy to fall back to.
    (published / "entities.sqlite").write_bytes(b"corrupt")
    with pytest.raises(DataPackNotAvailableError):
        DataPackLoader().load(published)


@pytest.mark.parametrize("cached", [False, True])
def test_download_removes_only_abandoned_stages(
    remote_metadata: DataPackMetadata,
    fake_downloads: list[str],
    cached: bool,
) -> None:
    from resolvekit._core.download_api import _download_modules

    superseded = download_module_data(
        remote_metadata.model_copy(update={"store_file": "older.sqlite"})
    )
    if cached:
        download_module_data(remote_metadata)

    # The killed download may have been for an earlier data version.
    root = superseded.parent
    old = time.time() - 2 * 24 * 60 * 60

    def stage(name: str) -> tuple[Path, Path]:
        partial = root / f".stage-{name}" / "pack" / "partial.sqlite"
        partial.parent.mkdir(parents=True)
        partial.write_bytes(b"partial")
        for path in (partial, partial.parent, partial.parent.parent):
            os.utime(path, (old, old))
        return partial.parent.parent, partial

    abandoned, _ = stage("abandoned")
    active, active_file = stage("active")
    os.utime(active_file)  # A slow download is still writing to this file.
    for path in (superseded, *superseded.iterdir()):
        os.utime(path, (old, old))

    module_id = remote_metadata.module_id
    result = _download_modules({module_id: (remote_metadata, root)}, force=False)

    assert (result[module_id] / "entities.sqlite").is_file()
    assert not abandoned.exists()
    assert active_file.is_file() and active.is_dir()
    assert (superseded / "older.sqlite").is_file()


def test_resolving_bundled_data_does_not_import_pooch() -> None:
    # Run in a fresh interpreter because this module has already imported pooch.
    script = (
        "import sys\n"
        "from resolvekit import Resolver\n"
        "assert Resolver.auto().resolve('France') is not None\n"
        "assert 'pooch' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
