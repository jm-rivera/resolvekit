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


def test_snapshot_covers_default_queries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No clean default benchmark query should need a live DC request."""
    pytest.importorskip("datacommons_client")
    from benchmarks.build.snapshot_data_commons import query_names
    from benchmarks.core.kernel import Query
    from benchmarks.tools.data_commons import _snapshot

    monkeypatch.chdir(tmp_path)
    adapter = DataCommonsAdapter()
    live = Mock(side_effect=AssertionError("unexpected live call"))
    monkeypatch.setattr(adapter, "fetch_names", live)
    names = query_names()
    assert names and set(_snapshot()) == set(names)
    for name in names:
        query = Query("id", name, (), "en", "country", "", "", (), "", None)
        response = adapter.resolve(query)
        assert response.status != "error"
        assert response.match_ids == tuple(_snapshot()[name])
    live.assert_not_called()


def test_cache_precedence_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("datacommons_client")
    from benchmarks.core.kernel import Query
    from benchmarks.tools import data_commons

    monkeypatch.chdir(tmp_path)
    query = Query("id", "France", (), "fr", "country", "", "", (), "", None)
    monkeypatch.setattr(data_commons, "_snapshot", lambda: {"France": ["pinned"]})

    def live(self, names):
        return {"entities": [{"node": names[0], "candidates": [{"dcid": "live"}]}]}

    monkeypatch.setattr(DataCommonsAdapter, "fetch_names", live)
    adapter = DataCommonsAdapter()
    assert adapter.resolve(query).match_ids == ("pinned",)
    adapter._cache.write(
        "France", "fr", {"entities": [{"candidates": [{"dcid": "local"}]}]}
    )
    assert adapter.resolve(query).match_ids == ("pinned",)
    explicit = DataCommonsAdapter(cache_dir=Path("benchmarks/cache/data_commons"))
    assert explicit.resolve(query).match_ids == ("local",)
    assert DataCommonsAdapter(refresh=True).resolve(query).match_ids == ("live",)
    assert DataCommonsAdapter(dc_instance="other.example").resolve(query).match_ids == (
        "live",
    )
    assert DataCommonsAdapter(cache_dir=tmp_path / "caller").resolve(
        query
    ).match_ids == ("live",)


def test_batch_order_missing_rows_and_negative_results() -> None:
    from benchmarks.build.snapshot_data_commons import extract

    a = {"node": "A", "candidates": [{"dcid": "one"}, {"dcid": "two"}]}
    b = {"node": "B", "candidates": []}
    assert extract(["A", "B"], {"entities": [b, a]}) == {"A": ["one", "two"], "B": []}
    assert extract(["A", "B"], {"entities": [a, {"node": "B"}]})["B"] == []
    for items in ([a], [a, a], [b, {"node": "X", "candidates": []}]):
        with pytest.raises(ValueError):
            extract(["A", "B"], {"entities": items})
