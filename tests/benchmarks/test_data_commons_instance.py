"""Benchmark responses and public credentials belong to one graph."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from benchmarks.tools.data_commons import DataCommonsAdapter


def test_cache_and_key_scoped_to_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("datacommons_client")
    monkeypatch.setattr(
        "benchmarks.tools.data_commons.socket.setdefaulttimeout", lambda _: None
    )
    monkeypatch.setenv("DATACOMMONS_API_KEY", "test")
    monkeypatch.setenv("DATA_COMMONS", "fallback")
    public = DataCommonsAdapter(cache_dir=tmp_path)
    custom = DataCommonsAdapter(cache_dir=tmp_path, dc_instance="custom.example")
    assert public._cache.cache_dir != custom._cache.cache_dir
    assert public._cache.cache_dir != tmp_path
    public._client_class = Mock()
    custom._client_class = Mock()
    public.warmup()
    custom.warmup()
    public._client_class.assert_called_once_with(
        dc_instance="datacommons.org", api_key="test"
    )
    custom._client_class.assert_called_once_with(dc_instance="custom.example")
