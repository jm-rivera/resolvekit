"""Tests for DATAPACK_DIR on domain packs."""

from pathlib import Path

from resolvekit.packs.geo.pack import GeoPack
from resolvekit.packs.org.pack import OrgPack


class TestGeoPackDatapackDir:
    def test_is_path(self):
        assert isinstance(GeoPack.DATAPACK_DIR, Path)

    def test_points_to_data_dir(self):
        assert GeoPack.DATAPACK_DIR.name == "data"
        assert GeoPack.DATAPACK_DIR.parent.name == "geo"

    def test_directory_exists(self):
        assert GeoPack.DATAPACK_DIR.is_dir()


class TestOrgPackDatapackDir:
    def test_is_path(self):
        assert isinstance(OrgPack.DATAPACK_DIR, Path)

    def test_points_to_data_dir(self):
        assert OrgPack.DATAPACK_DIR.name == "data"
        assert OrgPack.DATAPACK_DIR.parent.name == "org"

    def test_directory_exists(self):
        assert OrgPack.DATAPACK_DIR.is_dir()
