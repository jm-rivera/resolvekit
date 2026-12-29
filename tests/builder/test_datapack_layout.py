"""Tests for resolvekit.builder.datapack_layout."""

from __future__ import annotations

from pathlib import Path

import pytest

from resolvekit.builder.datapack_layout import (
    find_latest_datapack_dir,
    iter_datapack_dirs,
    module_pack_dir,
)


def _touch_metadata(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "metadata.json").write_text("{}")


def test_flat_layout_returns_module_dir(tmp_path: Path) -> None:
    pack = tmp_path / "geo" / "countries"
    _touch_metadata(pack)

    result = find_latest_datapack_dir(module_dir=pack)

    assert result == pack


def test_no_datapack_returns_none(tmp_path: Path) -> None:
    module_dir = tmp_path / "empty_module"
    module_dir.mkdir()

    result = find_latest_datapack_dir(module_dir=module_dir)

    assert result is None


def test_digit_only_flat_dir_name_is_returned(tmp_path: Path) -> None:
    """A directory named with digits is still a pack if it has metadata.json."""
    pack = tmp_path / "geo" / "2"
    _touch_metadata(pack)

    result = find_latest_datapack_dir(module_dir=pack)

    assert result == pack


def test_iter_flat_layout(tmp_path: Path) -> None:
    _touch_metadata(tmp_path / "geo" / "countries")
    _touch_metadata(tmp_path / "geo" / "admin1")

    result = iter_datapack_dirs(datapacks_root=tmp_path)

    assert set(result) == {
        tmp_path / "geo" / "countries",
        tmp_path / "geo" / "admin1",
    }


def test_iter_multiple_flat_dirs(tmp_path: Path) -> None:
    flat_geo = tmp_path / "geo" / "countries"
    flat_org = tmp_path / "org" / "ngo"
    _touch_metadata(flat_geo)
    _touch_metadata(flat_org)

    result = iter_datapack_dirs(datapacks_root=tmp_path)

    assert set(result) == {flat_geo, flat_org}


def test_iter_skips_dot_prefixed_staging_dirs(tmp_path: Path) -> None:
    """Publish staging directories (.<name>.incoming and .prev) are not packs."""
    real = tmp_path / "geo" / "countries"
    _touch_metadata(real)
    # Left by a running or crashed publish. They contain metadata.json.
    _touch_metadata(tmp_path / "geo" / ".countries.incoming")
    _touch_metadata(tmp_path / "geo" / ".countries.prev")

    result = iter_datapack_dirs(datapacks_root=tmp_path)

    assert result == [real]


def test_iter_root_not_exists_raises(tmp_path: Path) -> None:
    missing = tmp_path / "nonexistent"

    with pytest.raises(FileNotFoundError, match="nonexistent"):
        iter_datapack_dirs(datapacks_root=missing)


def test_iter_empty_root_returns_empty(tmp_path: Path) -> None:
    result = iter_datapack_dirs(datapacks_root=tmp_path)

    assert result == []


def test_module_pack_dir_simple(tmp_path: Path) -> None:
    result = module_pack_dir(module_id="geo.countries", datapacks_root=tmp_path)

    assert result == tmp_path / "geo" / "countries"


def test_module_pack_dir_multi_dot_subpath(tmp_path: Path) -> None:
    result = module_pack_dir(module_id="geo.sub.pack", datapacks_root=tmp_path)

    assert result == tmp_path / "geo" / "sub_pack"


def test_module_pack_dir_no_dot_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"'countries'"):
        module_pack_dir(module_id="countries", datapacks_root=tmp_path)


def test_module_pack_dir_empty_domain_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"'\.countries'"):
        module_pack_dir(module_id=".countries", datapacks_root=tmp_path)


def test_module_pack_dir_empty_subpath_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"'geo\.'"):
        module_pack_dir(module_id="geo.", datapacks_root=tmp_path)
