"""Regression coverage for platform-specific SQLite metadata."""

import os

import pytest


def test_descriptor_generation_uses_consistent_stat_source(tmp_path, monkeypatch):
    from resolvekit._core import sqlite_snapshot

    path = tmp_path / "source.sqlite"
    path.write_bytes(b"first")
    monkeypatch.setattr(sqlite_snapshot, "_RELIABLE_CTIME", False)
    real_stat = type(path).stat

    def different_device(self, *args, **kwargs):
        stat = real_stat(self, *args, **kwargs)
        if self != path:
            return stat
        fields = list(stat)
        fields[2] += 1
        return os.stat_result(fields)

    monkeypatch.setattr(type(path), "stat", different_device)
    snapshot = sqlite_snapshot.SQLiteSnapshot.capture(path)
    snapshot.assert_unchanged()
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed since verification"):
        snapshot.assert_unchanged()
