"""Tests of domain normalization and datapack paths."""

from __future__ import annotations

import pytest


class TestNormalizeDomain:
    def test_none_returns_none(self):
        from resolvekit._core.api.query.context import _normalize_domain

        assert _normalize_domain(None) is None

    def test_string_returns_frozenset(self):
        from resolvekit._core.api.query.context import _normalize_domain

        result = _normalize_domain("geo")
        assert result == frozenset({"geo"})

    def test_list_returns_frozenset(self):
        from resolvekit._core.api.query.context import _normalize_domain

        result = _normalize_domain(["geo", "org"])
        assert result == frozenset({"geo", "org"})

    def test_dotted_domain_raises(self):
        from resolvekit._core.api.query.context import _normalize_domain

        with pytest.raises(ValueError, match="dotted"):
            _normalize_domain("geo.admin1")

    def test_result_is_hashable(self):
        from resolvekit._core.api.query.context import _normalize_domain

        result = _normalize_domain("geo")
        # frozenset is hashable; this would raise if it were a plain set
        assert hash(result) is not None


class TestResolveDatapackPath:
    def test_missing_path_raises(self, tmp_path):
        from resolvekit._core.api.loading.module_catalog import _resolve_datapack_path

        with pytest.raises(FileNotFoundError):
            _resolve_datapack_path(str(tmp_path / "nonexistent"))

    def test_directory_without_metadata_raises(self, tmp_path):
        from resolvekit._core.api.loading.module_catalog import _resolve_datapack_path

        with pytest.raises(FileNotFoundError):
            _resolve_datapack_path(str(tmp_path))

    def test_path_object_returned_as_is(self, tmp_path):
        from resolvekit._core.api.loading.module_catalog import _resolve_datapack_path

        # Path objects are returned as-is even without metadata.json
        result = _resolve_datapack_path(tmp_path)
        assert result == tmp_path

    @pytest.mark.parametrize("as_path", [False, True])
    def test_from_datapacks_reports_missing_directory(self, tmp_path, as_path):
        from resolvekit import Resolver

        missing = tmp_path / "missing"
        if as_path:
            argument, message = missing, "DataPack directory not found"
        else:
            argument, message = str(missing), "Explicit datapack path not found"
        with pytest.raises(FileNotFoundError, match=message):
            Resolver.from_datapacks(datapack_paths=[argument])
