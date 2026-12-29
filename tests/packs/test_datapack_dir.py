"""Tests for DATAPACK_DIR on the geo pack."""

from pathlib import Path

from resolvekit.packs.geo.pack import GeoPack


class TestGeoPackDatapackDir:
    def test_is_path(self):
        assert isinstance(GeoPack.DATAPACK_DIR, Path)

    def test_points_to_data_dir(self):
        assert GeoPack.DATAPACK_DIR.name == "data"
        assert GeoPack.DATAPACK_DIR.parent.name == "geo"

    def test_directory_exists(self):
        assert GeoPack.DATAPACK_DIR.is_dir()
